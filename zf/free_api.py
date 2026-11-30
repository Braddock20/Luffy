"""zefame FREE services - the HTTP half.

zefame.com/free-services hands out, per device, one free order per window:

    245 views   100 views          every 48 h
    246 likes   10 likes           every 2 h
    247 subs    100 subscribers    every 24 h

The panel tracks the device by a UUID the page keeps in localStorage.  This
module speaks the same protocol over plain HTTP so we can ask "am I allowed
right now, and if not, when?" without opening a browser.

API: https://api.zefame.com/api_free.php
    GET  ?action=config
    GET  ?action=check&device=<uuid>&service=<id>&videoId=<id>
    POST ?action=order&service=<id>&link=<link>&uuid=<uuid>&videoId=<id>&cf_token=<token>

`check` is free and idempotent.  `order` is the one that consumes the window -
and it consumes it even when it fails, so we never call it without a valid
Turnstile token in hand.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("zf.free")

API_URL = "https://api.zefame.com/api_free.php"
BASE = "https://zefame.com"

# service id -> (page slug, label, quantity, timer seconds, needs)
FREE_SERVICES = {
    245: {"key": "views", "page": "/free-youtube-views", "label": "YouTube views",
          "quantity": 100, "timer_seconds": 172800, "timer": "48h",
          "needs": "video", "page_id": "YOUTUBE_VIEWS_SERVICE_ID"},
    246: {"key": "likes", "page": "/free-youtube-likes", "label": "YouTube likes",
          "quantity": 10, "timer_seconds": 7200, "timer": "2h",
          "needs": "video", "page_id": "YOUTUBE_LIKES_SERVICE_ID"},
    247: {"key": "subs", "page": "/free-youtube-subscribers", "label": "YouTube subscribers",
          "quantity": 100, "timer_seconds": 86400, "timer": "24h",
          "needs": "channel", "page_id": "YOUTUBE_SERVICE_ID"},
}

KEY_TO_ID = {v["key"]: k for k, v in FREE_SERVICES.items()}

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/125.0 Safari/537.36")


def _get(url, timeout=30):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Referer": BASE + "/free-services",
        "X-Requested-With": "XMLHttpRequest",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        log.warning("free api request failed %s: %s", url, exc)
        return ""


def call_raw(params, timeout=30):
    """GET the free API with arbitrary parameters, decoded JSON."""
    raw = _get(f"{API_URL}?{urllib.parse.urlencode(params)}", timeout=timeout)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"success": False, "message": raw[:160] or "no response"}


def config():
    """The whole free catalogue (all platforms)."""
    raw = _get(f"{API_URL}?action=config")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data.get("data") or {}


def youtube_free():
    """Just the YouTube free services, from the live config."""
    cfg = config()
    yt = cfg.get("youtube") or {}
    out = []
    for svc in yt.get("services", []):
        sid = int(svc.get("id", 0))
        known = FREE_SERVICES.get(sid, {})
        out.append({
            "id": sid,
            "key": known.get("key") or svc.get("name", "").lower(),
            "name": svc.get("name"),
            "quantity": svc.get("quantity", known.get("quantity")),
            "timer": svc.get("timer", known.get("timer")),
            "timer_seconds": svc.get("timerSeconds", known.get("timer_seconds")),
            "badge": svc.get("badge"),
            "available": svc.get("available"),
            "url": svc.get("url"),
        })
    return out


def extract_target_id(link, needs="video"):
    """Same normalisation the panel's pages do before calling the API.

    video   -> the 11 character video id
    channel -> the matched channel URL fragment (youtube.com/@handle, /channel/UC...)
    """
    link = (link or "").strip()
    if needs == "channel":
        for pat in (r"youtube\.com/@[a-zA-Z0-9._-]+",
                    r"youtube\.com/channel/[a-zA-Z0-9_-]+",
                    r"youtube\.com/c/[a-zA-Z0-9._-]+",
                    r"youtube\.com/user/[a-zA-Z0-9._-]+"):
            m = re.search(pat, link)
            if m:
                return m.group(0)
        return link
    for pat in (r"[?&]v=([a-zA-Z0-9_-]{11})", r"youtu\.be/([a-zA-Z0-9_-]{11})",
                r"youtube\.com/embed/([a-zA-Z0-9_-]{11})",
                r"m\.youtube\.com/watch\?v=([a-zA-Z0-9_-]{11})",
                r"youtube\.com/live/([a-zA-Z0-9_-]{11})",
                r"youtube\.com/shorts/([a-zA-Z0-9_-]{11})"):
        m = re.search(pat, link)
        if m:
            return m.group(1)
    return link


def check(device, service_id, target_id):
    """Is this device allowed to use the service right now?

    Returns {"allowed": bool, "time_left": seconds|None, "message": str}.
    """
    qs = urllib.parse.urlencode({
        "action": "check", "device": device, "service": service_id, "videoId": target_id,
    })
    raw = _get(f"{API_URL}?{qs}")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {"allowed": False, "time_left": None, "message": raw[:120] or "no response"}
    payload = data.get("data") or {}
    return {
        "allowed": bool(payload.get("allowed", data.get("success"))),
        "time_left": payload.get("timeLeft"),
        "block_type": payload.get("blockType"),
        "message": payload.get("message") or data.get("message") or "",
    }


def next_allowed_at(time_left_seconds):
    import time

    return time.time() + float(time_left_seconds or 0)
