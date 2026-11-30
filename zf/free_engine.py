"""The smart loop for the free tier.

Every cycle it:

  1. picks the targets that apply to each free service (rotation order:
     least recently claimed first, pinned targets only if any are pinned);
  2. asks the panel whether that (service, target) window is open - a free
     HTTP call that never consumes anything;
  3. if it is open, claims it in the browser and records the result;
  4. if it is locked, remembers when it reopens so we do not hammer the API.

Two rules the panel taught us and this engine obeys:

* a refused attempt still burns the window, so we never press the button
  without a valid Turnstile token;
* the window is per (service, target), so rotating over several links is
  what multiplies the free volume - and every target gets its own window.
"""

from __future__ import annotations

import logging
import time

from . import free_catalog as fc
from .free_api import API_URL

log = logging.getLogger("zf.engine")

DEFAULT_POLL = 120          # seconds between checks of the same target
MAX_LOCK_SLEEP = 900        # never sleep longer than 15 min on a locked window
ANTIBOT_BACKOFF = 1800      # the anti-bot refused the token: back off 30 min


class FreeEngine:
    def __init__(self, ledger, store, client=None, claimer=None, device=None,
                 poll=None, max_claims_per_cycle=None, headless=True):
        self.ledger = ledger
        self.store = store
        self.client = client
        self.claimer = claimer
        self.device = device
        self.poll = poll if poll is not None else ledger.get_setting("poll", DEFAULT_POLL)
        self.max_claims = (max_claims_per_cycle
                           if max_claims_per_cycle is not None
                           else ledger.get_setting("max_claims_per_cycle", 3))
        self.headless = headless
        self.disabled = set(ledger.get_setting("disabled_services", []))
        self.stats = {"cycles": 0, "checks": 0, "claims": 0, "failed": 0, "units": 0}

    # --------------------------------------------------------------- helpers
    def set_disabled(self, service_ids):
        self.disabled = set(int(x) for x in service_ids)
        self.ledger.set_setting("disabled_services", sorted(self.disabled))

    def _check(self, service, link, target_id):
        params = {"action": "check", "device": self.device, "service": service["id"]}
        if service.get("id_param"):
            params[service["id_param"]] = target_id or ""
        if service.get("check_link"):
            params["link"] = link
        raw = self.client.call_raw(params)
        data = raw.get("data") or {}
        allowed = bool(data.get("allowed", raw.get("success")))
        time_left = data.get("timeLeft")
        # the panel echoes the canonical id it resolved - use it for the order
        canonical = None
        for key in ("videoId", "postId", "tweetId", "username"):
            if data.get(key):
                canonical = data[key]
                break
        return {
            "allowed": allowed,
            "time_left": time_left,
            "reset_time": data.get("resetTime"),
            "message": data.get("message") or raw.get("message") or "",
            "canonical": canonical,
        }

    # ------------------------------------------------------------------ tick
    def tick(self):
        self.stats["cycles"] += 1
        results = []
        now = time.time()

        for service in fc.SERVICES:
            if service["id"] in self.disabled:
                continue
            targets = self.store.for_service(service)
            if not targets:
                continue
            claims_here = 0
            for target in targets:
                if claims_here >= self.max_claims:
                    break
                nxt = target.get("next_check_at") or 0
                if nxt and nxt > now:
                    continue
                link = target["link"]
                tid = fc.target_id(service, link)
                try:
                    st = self._check(service, link, tid)
                except Exception as exc:  # noqa: BLE001
                    log.warning("check failed for %s: %s", link, exc)
                    self.store.note_check(target["id"], False, str(exc), now + self.poll)
                    continue
                self.stats["checks"] += 1

                if not st["allowed"]:
                    wait = st["time_left"]
                    if wait:
                        next_at = now + min(int(wait), MAX_LOCK_SLEEP)
                    elif st["reset_time"]:
                        next_at = now + MAX_LOCK_SLEEP
                    else:
                        next_at = now + self.poll
                    self.store.note_check(target["id"], False, st["message"], next_at)
                    continue

                # window is open -> claim it
                use_id = st["canonical"] or tid or ""
                res = self._claim(service, link, use_id)
                if res.get("ok"):
                    claims_here += 1
                    self.stats["claims"] += 1
                    self.stats["units"] += service["qty"]
                    self.store.note_claim(target["id"], delivered=service["qty"], ok=True,
                                          message=res.get("message", ""))
                elif res.get("antabot"):
                    # the token was never minted, so NOTHING was ordered and no
                    # window was burned - do not count it as a claim at all
                    self.stats["antabot"] = self.stats.get("antabot", 0) + 1
                    self.store.note_check(target["id"], False, res.get("message", ""),
                                          now + ANTIBOT_BACKOFF, status="blocked")
                    log.warning("anti-bot blocked %s: %s", link, res.get("message"))
                else:
                    self.stats["failed"] += 1
                    # a refused order still burns the window - back off for it
                    self.store.note_check(target["id"], False, res.get("message", ""),
                                          now + self.poll)
                    self.store.note_claim(target["id"], ok=False, message=res.get("message", ""))
                results.append({"service": service["id"], "target": target["id"],
                                "link": link, "ok": bool(res.get("ok")),
                                "message": res.get("message", "")})
        return results

    def _claim(self, service, link, target_id):
        if self.claimer is None:
            return {"ok": False, "message": "no claimer configured"}
        try:
            return self.claimer(service, link, target_id)
        except Exception as exc:  # noqa: BLE001
            log.error("claim failed for %s %s: %s", service["id"], link, exc, exc_info=True)
            return {"ok": False, "message": str(exc)}

    # ---------------------------------------------------------------- status
    def status(self):
        out = []
        for service in fc.SERVICES:
            targets = self.store.for_service(service)
            out.append({
                "service": fc.describe(service),
                "disabled": service["id"] in self.disabled,
                "targets": len(targets),
                "pinned": sum(1 for t in targets if t["pinned"]),
                "next": min((t.get("next_check_at") or 0) for t in targets) if targets else None,
                "last": max((t.get("last_claim_at") or 0) for t in targets) if targets else None,
                "claims": sum(t.get("claims") or 0 for t in targets),
                "delivered": sum(t.get("delivered") or 0 for t in targets),
            })
        return out
