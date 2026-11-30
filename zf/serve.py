"""The control panel: a tiny HTTP server + the free-tier engine loop.

    zf serve --port 8080

One process, two jobs:
  * serve the dashboard (paste a link, pin a target, watch the timers)
  * run the engine: check every free window, claim it the moment it opens

The server is stdlib only.  The claimer needs Playwright + Chromium, and if
that is missing the panel still runs - it just reports that it cannot claim
and keeps checking.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import free_catalog as fc
from . import free_claim
from .api import FakeClient
from .free_api import call_raw
from .free_engine import FreeEngine
from .ledger import Ledger
from .targets import TargetStore

log = logging.getLogger("zf.serve")
UI_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui.html")


class Panel:
    """Everything the HTTP layer needs, in one place."""

    def __init__(self, db="./data/zefame.db", profile_dir="./data/chrome-profile",
                 headless=True, poll=None, run_engine=True):
        self.ledger = Ledger(db)
        self.store = TargetStore(self.ledger)
        self.device = free_claim.device_uuid()
        self.headless = headless
        self.poll = poll or self.ledger.get_setting("poll", 120)
        self.claimer = None
        self.claimer_error = ""
        try:
            self.claimer = free_claim.make_claimer(
                profile_dir=profile_dir, headless=headless,
                screenshot_dir="./data/claims")
        except Exception as exc:  # noqa: BLE001
            self.claimer_error = str(exc)
            log.warning("claimer unavailable: %s", exc)

        class _Client:
            @staticmethod
            def call_raw(params):
                return call_raw(params)

        self.client = _Client()
        self.engine = FreeEngine(self.ledger, self.store, client=self.client,
                                 claimer=self.claimer, device=self.device,
                                 poll=self.poll)
        self.running = False
        self.thread = None
        self._lock = threading.Lock()
        if run_engine:
            self.start()

    # ------------------------------------------------------------- engine
    def start(self):
        with self._lock:
            if self.running:
                return
            self.running = True
            self.thread = threading.Thread(target=self._loop, daemon=True)
            self.thread.start()
            log.info("engine started (poll %ss)", self.poll)

    def stop(self):
        with self._lock:
            self.running = False
        log.info("engine stopped")

    def _loop(self):
        while self.running:
            try:
                results = self.engine.tick()
                if results:
                    log.info("cycle: %s", json.dumps(results, default=str)[:400])
            except Exception as exc:  # noqa: BLE001
                log.error("engine cycle failed: %s", exc, exc_info=True)
            for _ in range(max(10, int(self.poll))):
                if not self.running:
                    break
                time.sleep(1)

    def tick_now(self):
        try:
            return self.engine.tick()
        except Exception as exc:  # noqa: BLE001
            return [{"error": str(exc)}]

    # -------------------------------------------------------------- state
    def state(self):
        claims = self.ledger.free_claims()
        return {
            "device": self.device,
            "engine": {
                "running": self.running,
                "claimer": bool(self.claimer),
                "claimer_error": self.claimer_error,
                "poll": self.poll,
                "stats": self.engine.stats,
            },
            "services": self.engine.status(),
            "targets": self.store.all(),
            "claims": claims[-40:][::-1],
            "totals": {
                "targets": len(self.store.all()),
                "claims": len(claims),
                "units": sum(c.get("service") and 0 or 0 for c in claims) or self.engine.stats["units"],
            },
        }


class Handler(BaseHTTPRequestHandler):
    panel: Panel = None  # set in serve()

    def log_message(self, *_args):
        return

    # -------------------------------------------------------------- helpers
    def _json(self, code, body):
        payload = json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}

    # ----------------------------------------------------------------- GET
    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0].rstrip("/") or "/"
        if path == "/":
            try:
                with open(UI_FILE, "r", encoding="utf-8") as fh:
                    html = fh.read()
            except OSError:
                return self._json(500, {"error": "ui.html missing"})
            body = html.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        if path == "/api/state":
            return self._json(200, self.panel.state())
        if path == "/api/services":
            return self._json(200, [fc.describe(s) for s in fc.SERVICES])
        if path == "/api/health":
            return self._json(200, {"ok": True, "running": self.panel.running})
        return self._json(404, {"error": "not found"})

    # ---------------------------------------------------------------- POST
    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0].rstrip("/")
        body = self._body()
        panel = self.panel

        if path == "/api/targets":
            link = (body.get("link") or "").strip()
            if not link:
                return self._json(400, {"error": "no link"})
            platform, kind = fc.classify(link)
            if platform == "youtube" and kind == "profile" and body.get("discover", True):
                res = panel.store.discover_youtube(link, limit=int(body.get("limit") or 20))
                return self._json(200, {"ok": True, "mode": "discover", **res})
            rid = panel.store.add(link, platform=platform, kind=kind,
                                  pinned=bool(body.get("pinned")))
            if not rid:
                return self._json(400, {"error": "unrecognised link - paste a video, post, "
                                                 "reel, tweet, channel or profile link"})
            return self._json(200, {"ok": True, "id": rid, "platform": platform, "kind": kind})

        if path.startswith("/api/targets/") and path.endswith("/pin"):
            rid = int(path.split("/")[3])
            panel.store.set_pinned(rid, bool(body.get("pinned", True)))
            return self._json(200, {"ok": True})
        if path.startswith("/api/targets/") and path.endswith("/toggle"):
            rid = int(path.split("/")[3])
            target = panel.store.get(rid)
            if target:
                panel.store.set_enabled(rid, not target["enabled"])
            return self._json(200, {"ok": True})
        if path.startswith("/api/targets/") and path.endswith("/delete"):
            rid = int(path.split("/")[3])
            panel.store.remove(rid)
            return self._json(200, {"ok": True})

        if path.startswith("/api/service/") and path.endswith("/toggle"):
            sid = int(path.split("/")[3])
            disabled = set(panel.engine.disabled)
            if sid in disabled:
                disabled.discard(sid)
            else:
                disabled.add(sid)
            panel.engine.set_disabled(disabled)
            return self._json(200, {"ok": True, "disabled": sorted(disabled)})

        if path == "/api/engine/start":
            panel.start()
            return self._json(200, {"ok": True, "running": True})
        if path == "/api/engine/stop":
            panel.stop()
            return self._json(200, {"ok": True, "running": False})
        if path == "/api/engine/tick":
            return self._json(200, {"ok": True, "results": panel.tick_now()})
        if path == "/api/settings":
            if body:
                for key in ("poll", "max_claims_per_cycle"):
                    if key in body:
                        panel.ledger.set_setting(key, body[key])
                panel.engine.poll = panel.ledger.get_setting("poll", 120)
                panel.engine.max_claims = panel.ledger.get_setting("max_claims_per_cycle", 3)
            return self._json(200, {"ok": True})

        return self._json(404, {"error": "not found"})


def serve(db="./data/zefame.db", port=8080, host="0.0.0.0", headless=True,
          poll=None, run_engine=True):
    panel = Panel(db=db, headless=headless, poll=poll, run_engine=run_engine)
    Handler.panel = panel
    httpd = ThreadingHTTPServer((host, port), Handler)
    log.info("control panel on http://%s:%s (device %s)", host, port, panel.device)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        panel.stop()
        httpd.server_close()
