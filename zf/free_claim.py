"""zefame FREE services - the browser half.

The free pages are protected by a Cloudflare Turnstile widget (sitekey
0x4AAAAAACWzOmyoRZoUyJWP, invisible size) and a 60 second on-page countdown
before the order is sent.  We let a real browser do exactly what a human does:

    open the free page -> paste the link -> press "Obtenir" -> wait out the
    countdown -> the page posts ?action=order with its Turnstile token

Everything the browser owns (the device UUID in localStorage, the Turnstile
session) is kept in a persistent profile directory, so the same device keeps
its timers across runs.  The one rule that matters: the panel counts a window
as consumed even when the order is refused, so we never press the button
without a valid token - the page itself resolves the token first.

Memory: a Chromium instance needs ~300-400 MB.  That is fine on a laptop or a
paid Render instance; it does NOT fit next to a 512 MB Render free-tier
worker, which is why this half is a separate, on-demand command.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid as uuidlib

from . import free_api

log = logging.getLogger("zf.free.claim")

DEVICE_FILE = "./data/device.json"

CHROME_ARGS = [
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--disable-extensions",
    "--disable-background-networking",
    "--no-first-run",
    "--no-default-browser-check",
    "--mute-audio",
]


def device_uuid(path=DEVICE_FILE):
    """Our device identity for the free tier - persisted, never rotated.

    The panel keys the free windows on this identifier, so it must stay the
    same between runs (that is how the 2 h / 24 h / 48 h windows work).
    """
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("uuid"):
            return data["uuid"]
    except (OSError, json.JSONDecodeError):
        pass
    new = str(uuidlib.uuid4())
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"uuid": new, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, fh, indent=2)
    log.info("new free-tier device id: %s", new)
    return new


def _result_message(page):
    for sel in ("#error-message", "#success-message", ".fsc-freeservice-container"):
        try:
            el = page.query_selector(sel)
        except Exception:  # noqa: BLE001
            el = None
        if el:
            try:
                txt = (el.inner_text() or "").strip()
            except Exception:  # noqa: BLE001
                txt = ""
            if txt:
                return re.sub(r"\s+", " ", txt)[:300]
    return ""


def claim(service_key, link, device=None, profile_dir="./data/chrome-profile",
          headless=True, timeout=240, screenshot_dir=None):
    """Claim one free order. Returns {"ok": bool, "message": str, "elapsed": s}."""
    sid = free_api.KEY_TO_ID.get(service_key)
    if not sid:
        raise ValueError(f"unknown free service {service_key!r}; use {sorted(free_api.KEY_TO_ID)}")
    svc = free_api.FREE_SERVICES[sid]
    device = device or device_uuid()
    url = free_api.BASE + svc["page"]

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "playwright is required for the free claimer: pip install playwright "
            "&& playwright install chromium"
        ) from exc

    os.makedirs(profile_dir, exist_ok=True)
    started = time.time()
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            profile_dir,
            headless=headless,
            args=CHROME_ARGS,
            viewport={"width": 1280, "height": 900},
            locale="en-US",
        )
        try:
            context.add_init_script(
                "try { localStorage.setItem('deviceUUID', %s); } catch (e) {}" % json.dumps(device)
            )
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_selector("#youtube-link", timeout=30000)
            page.fill("#youtube-link", link)
            time.sleep(1.5)
            page.click("#submit-btn")

            # the page shows the countdown, then submits with its Turnstile token
            deadline = time.time() + timeout
            state = None
            while time.time() < deadline:
                if page.query_selector("#success-page") and page.is_visible("#success-page"):
                    state = "success"
                    break
                if page.query_selector("#error-page") and page.is_visible("#error-page"):
                    state = "error"
                    break
                time.sleep(2)
            message = _result_message(page)
            if screenshot_dir:
                os.makedirs(screenshot_dir, exist_ok=True)
                stamp = time.strftime("%Y%m%d-%H%M%S")
                page.screenshot(path=os.path.join(screenshot_dir, f"{service_key}-{stamp}.png"))
            ok = state == "success"
            return {
                "ok": ok,
                "state": state or "timeout",
                "message": message,
                "service": sid,
                "link": link,
                "device": device,
                "elapsed": round(time.time() - started, 1),
            }
        finally:
            try:
                context.close()
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------- engine hook
IN_PAGE_ORDER = """
async (args) => {
  if (typeof getTurnstileToken !== 'function') {
    return {success: false, message: 'turnstile helper missing'};
  }
  const token = await getTurnstileToken();
  const body = new URLSearchParams();
  body.append('service', args.service);
  body.append('link', args.link);
  body.append('uuid', args.uuid);
  if (args.id_param) { body.append(args.id_param, args.id_value || ''); }
  body.append('cf_token', token);
  const resp = await fetch(args.api, {
    method: 'POST',
    headers: {'Content-Type': 'application/x-www-form-urlencoded'},
    body: body.toString()
  });
  const text = await resp.text();
  try { return JSON.parse(text); } catch (e) { return {success: false, message: text.slice(0, 200)}; }
}
"""


def probe_token(service_key="likes", profile_dir="./data/chrome-profile", headless=True,
                timeout=90):
    """Can this machine/IP mint a Turnstile token at all?

    Opens the free page and asks the widget for a token WITHOUT posting
    anything - no window is consumed.  Use it before trusting the daemon:
    Cloudflare refuses datacenter IPs, and every refused *order* burns a
    window, so you want to know before the daemon starts clicking.
    """
    from . import free_catalog as fc

    sid = free_api.KEY_TO_ID.get(service_key)
    if not sid:
        raise ValueError(f"unknown free service {service_key!r}")
    svc = fc.BY_ID.get(sid)
    url = "https://zefame.com" + (svc.get("page") if svc else "/free-youtube-likes")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        return {"ok": False, "message": "playwright is not installed"}

    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            profile_dir, headless=headless, args=CHROME_ARGS,
            viewport={"width": 1280, "height": 900}, locale="en-US",
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(2000)
            res = page.evaluate("""async () => {
                if (typeof getTurnstileToken !== 'function')
                    return {ok:false, message:'turnstile helper not on the page'};
                try {
                    const token = await getTurnstileToken();
                    return {ok: !!token, message: token ? 'token minted' : 'empty token'};
                } catch (e) {
                    return {ok:false, message: 'Turnstile verification failed'};
                }
            }""")
            res["url"] = url
            res["headless"] = headless
            return res
        finally:
            try:
                context.close()
            except Exception:  # noqa: BLE001
                pass


def make_claimer(profile_dir="./data/chrome-profile", headless=True, timeout=120,
                 screenshot_dir=None):
    """Return a callable(service, link, target_id) -> {"ok":bool,"message":str}.

    It drives the real page (so Cloudflare sees a real browser), mints the
    Turnstile token in the page's own scope and posts the order from there -
    which also skips the client side 60 second countdown.
    """
    from . import free_catalog as fc

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "playwright is required for the free claimer: pip install playwright "
            "&& playwright install chromium"
        ) from exc

    def claim(service, link, target_id=""):
        url = free_api.BASE + service.get("page") or ""
        started = time.time()
        with sync_playwright() as pw:
            context = pw.chromium.launch_persistent_context(
                profile_dir, headless=headless, args=CHROME_ARGS,
                viewport={"width": 1280, "height": 900}, locale="en-US",
            )
            try:
                context.add_init_script(
                    "try { localStorage.setItem('deviceUUID', %s); } catch (e) {}"
                    % json.dumps(device_uuid())
                )
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(1500)

                if page.evaluate("() => typeof IS_MAINTENANCE !== 'undefined' && IS_MAINTENANCE"):
                    return {"ok": False, "message": "panel marks this service as in maintenance"}

                input_id = fc.LINK_INPUT.get(service["platform"])
                if input_id:
                    try:
                        page.fill(f"#{input_id}", link)
                    except Exception:  # noqa: BLE001 - the id may differ per page
                        pass

                try:
                    data = page.evaluate(IN_PAGE_ORDER, {
                        "api": free_api.API_URL,
                        "service": str(service["id"]),
                        "link": link,
                        "uuid": device_uuid(),
                        "id_param": service.get("id_param"),
                        "id_value": target_id or "",
                    })
                except Exception as exc:  # noqa: BLE001
                    # the token could not be minted -> nothing was posted, so no
                    # window was burned.  Say so loudly: it is usually the IP.
                    msg = str(exc)
                    if "Turnstile" in msg or "turnstile" in msg:
                        msg = ("anti-bot refused to issue a token from this machine "
                               "(datacenter IP?). Nothing was ordered and no window "
                               "was burned.")
                    return {"ok": False, "message": msg[:300], "antabot": True,
                            "elapsed": round(time.time() - started, 1)}
                message = (data.get("message") or "") if isinstance(data, dict) else str(data)
                ok = bool(isinstance(data, dict) and data.get("success"))
                if screenshot_dir and not ok:
                    os.makedirs(screenshot_dir, exist_ok=True)
                    stamp = time.strftime("%Y%m%d-%H%M%S")
                    page.screenshot(path=os.path.join(screenshot_dir, f"svc{service['id']}-{stamp}.png"))
                return {"ok": ok, "message": message, "raw": data,
                        "elapsed": round(time.time() - started, 1)}
            finally:
                try:
                    context.close()
                except Exception:  # noqa: BLE001
                    pass

    return claim


def status(service_key, link, device=None):
    """Pure HTTP status: are we allowed right now, and when is the next window?"""
    sid = free_api.KEY_TO_ID.get(service_key)
    if not sid:
        raise ValueError(f"unknown free service {service_key!r}")
    svc = free_api.FREE_SERVICES[sid]
    device = device or device_uuid()
    target = free_api.extract_target_id(link, svc["needs"])
    res = free_api.check(device, sid, target)
    res.update({
        "service": sid,
        "key": service_key,
        "label": svc["label"],
        "quantity": svc["quantity"],
        "timer": svc["timer"],
        "link": link,
        "target_id": target,
    })
    return res
