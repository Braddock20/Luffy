"""Long-running worker for Render (free tier).

    ZF_CAMPAIGN=/etc/zf/campaign.json   campaign spec (or ZF_CAMPAIGN_JSON inline)
    ZF_API key: ZEFAME_API_KEY
    ZF_INTERVAL_SEC=600                 cycle length
    ZF_BUDGET_EUR=50                    hard daily ceiling
    ZF_PACE=balanced                    instant | balanced | organic
    ZF_HTTP=1                           also expose /health /status on $PORT

The worker never sleeps on the panel: every cycle it refreshes order status,
refills what the panel lost, and re-orders whatever the target is still
missing, up to the budget.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config as cfgmod
from . import monitor
from . import preflight
from .api import ZefameClient
from .executor import execute_plan
from .ledger import Ledger
from .planner import plan_campaign

log = logging.getLogger("zf.worker")
_STOP = threading.Event()


def _install_signals():
    def handler(signum, _frame):
        log.info("signal %s received, finishing current cycle", signum)
        _STOP.set()

    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)


def build():
    spec = preflight.resolve_links(cfgmod.load_spec())
    cfg = cfgmod.settings(spec)
    key = cfgmod.api_key()
    if not key:
        raise SystemExit("ZEFAME_API_KEY is required")
    client = ZefameClient(key)
    catalog = cfgmod.resolve_catalog(client, use_live=True)
    ledger = Ledger(cfg["db"])
    group = spec.get("name", "default")
    ledger.save_campaign(group, group, json.dumps(spec))
    return spec, cfg, client, catalog, ledger, group


def cold_start(spec, cfg, client, catalog, ledger, group):
    """Place the initial wave when the ledger is empty (fresh boot).

    Render's free tier has no persistent disk, so a redeploy wipes the ledger
    and the worker would forget its orders.  Set ZF_COLD_START=0 to keep the
    worker from re-ordering on boot, and point ZF_DB at a persistent disk if
    you want the state to survive restarts.
    """
    if os.environ.get("ZF_COLD_START", "1").strip().lower() in ("0", "false", "no"):
        log.info("cold start disabled (ZF_COLD_START=0)")
        return
    if ledger.orders(group_id=group):
        log.info("ledger already has orders for %s - skipping cold start", group)
        return
    plan = plan_campaign(spec, catalog, budget_eur=cfg["budget_eur"], pace=cfg["pace"])
    log.info("cold start: placing %s initial order(s), %.2f EUR",
             len(plan.chunks), plan.total_cost)
    result = execute_plan(plan, client, ledger, cfg, group_id=group)
    log.info("cold start done: %s placed, %s failed",
             len(result["placed"]), len(result["failed"]))


def run_cycle(spec, cfg, client, catalog, ledger, group):
    out = monitor.cycle(spec, client, ledger, catalog, cfg, group_id=group)
    status = out.get("status", {})
    top = out.get("topup", {})
    log.info(
        "cycle | open=%s updated=%s delivered=%s | refills=%s | topup_orders=%s | spend_today=%.2f",
        status.get("checked"), status.get("updated"), status.get("delivered"),
        len(out.get("new_refills", [])), top.get("placed", 0), ledger.spend_today(),
    )
    for m in top.get("topups", []):
        log.info("  gap: %s %s -> %s/%s missing", m["family"], m["link"], m["gap"], m["target"])
    return out


def serve_http(cfg, spec, client, catalog, ledger, group):
    port = int(os.environ.get("PORT", "8080"))

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body):
            payload = json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):  # noqa: N802
            if self.path.rstrip("/") in ("/health", ""):
                self._send(200, {"ok": True, "spend_today": ledger.spend_today()})
            elif self.path.rstrip("/") == "/status":
                self._send(200, {"orders": ledger.orders()})
            elif self.path.rstrip("/") == "/plan":
                plan = plan_campaign(spec, catalog, budget_eur=cfg["budget_eur"], pace=cfg["pace"])
                self._send(200, plan.as_dict())
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            if self.path.rstrip("/") == "/topup":
                out = monitor.topup(spec, client, ledger, catalog, cfg, group_id=group)
                self._send(200, out)
            else:
                self._send(404, {"error": "not found"})

        def log_message(self, *_args):
            return

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("http endpoint on :%s (/health /status /plan /topup)", port)


def main():
    logging.basicConfig(
        level=os.environ.get("ZF_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    _install_signals()
    spec, cfg, client, catalog, ledger, group = build()
    if os.environ.get("ZF_HTTP", "").strip() in ("1", "true", "yes"):
        serve_http(cfg, spec, client, catalog, ledger, group)

    interval = max(30, int(cfg["interval_sec"]))
    log.info("worker up: interval=%ss budget=%s pace=%s hold=%s db=%s",
             interval, cfg["budget_eur"], cfg["pace"], cfg["hold"], cfg["db"])

    try:
        cold_start(spec, cfg, client, catalog, ledger, group)
    except Exception as exc:  # noqa: BLE001
        log.error("cold start failed: %s", exc, exc_info=True)

    # first cycle immediately so the campaign is live within seconds of boot
    while not _STOP.is_set():
        try:
            run_cycle(spec, cfg, client, catalog, ledger, group)
        except Exception as exc:  # noqa: BLE001 - never die on a transient error
            log.error("cycle failed: %s", exc, exc_info=True)
        deadline = time.time() + interval
        while not _STOP.is_set() and time.time() < deadline:
            time.sleep(1)
    log.info("worker stopped")


if __name__ == "__main__":
    main()
