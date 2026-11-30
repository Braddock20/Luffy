"""Order executor: turns a plan into live panel orders, fast and in parallel."""

from __future__ import annotations

import logging
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .api import ZefameError
from .planner import PACE

log = logging.getLogger("zf.exec")


class BudgetGuard:
    """Hard ceiling on how much we are allowed to spend in a day."""

    def __init__(self, ledger, budget_eur):
        self.lock = threading.Lock()
        self.ledger = ledger
        self.budget = float(budget_eur) if budget_eur else None
        self.spent = ledger.spend_today() if budget_eur else 0.0

    def allow(self, amount):
        if self.budget is None:
            return True, 0.0
        with self.lock:
            left = self.budget - self.spent
            if amount <= left + 0.005:  # one cent of rounding tolerance
                self.spent += amount
                return True, left
            return False, left

    def remaining(self):
        if self.budget is None:
            return float("inf")
        with self.lock:
            return round(self.budget - self.spent, 2)


def execute_plan(plan, client, ledger, cfg=None, dry_run=False, group_id=None):
    """Place every order of `plan`. Returns a summary dict."""
    cfg = cfg or {}
    preset = PACE.get(plan.pace, PACE["balanced"])
    guard = BudgetGuard(ledger, cfg.get("budget_eur", plan.budget_eur))
    summary = {"placed": [], "failed": [], "skipped": [], "cost": 0.0, "errors": []}

    for wave in plan.waves:
        chunks = plan.by_wave(wave)
        if wave != plan.waves[0] and preset["wave_delay"]:
            time.sleep(preset["wave_delay"] + random.uniform(0, preset["jitter"]))

        def place(chunk):
            if not dry_run:
                allowed, left = guard.allow(chunk.cost)
                if not allowed:
                    return ("skip", chunk, f"budget ceiling reached (left {left:.2f} EUR)")
            if dry_run:
                return ("dry", chunk, "")
            try:
                order_id = client.add_order(
                    service=chunk.service,
                    link=chunk.link,
                    quantity=chunk.qty,
                    runs=chunk.runs,
                    interval=chunk.interval,
                    comments=chunk.comments,
                    username=chunk.username,
                )
            except ZefameError as exc:
                return ("fail", chunk, str(exc))
            ledger.add_order(
                group_id=group_id,
                panel_order_id=order_id,
                service=chunk.service,
                service_name=chunk.service_name,
                family=chunk.family,
                link=chunk.link,
                qty=chunk.qty,
                runs=chunk.runs,
                interval=chunk.interval,
                wave=chunk.wave,
                status="In progress",
                delivered=0,
                cost=chunk.cost,
            )
            ledger.record_spend(chunk.cost, f"{chunk.family} qty={chunk.qty} svc={chunk.service}")
            return ("ok", chunk, order_id)

        workers = max(1, int(preset["concurrency"]))
        jitter = float(preset["jitter"])
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(lambda c: _place_with_jitter(place, c, jitter), chunks))

        for status, chunk, info in results:
            if status == "ok":
                summary["placed"].append((chunk, info))
                summary["cost"] += chunk.cost
                log.info("order %s svc=%s qty=%s cost=%.2f", info, chunk.service, chunk.qty, chunk.cost)
            elif status == "dry":
                summary["skipped"].append((chunk, "dry-run"))
                summary["cost"] += chunk.cost
                log.info("[dry] svc=%s family=%s qty=%s cost=%.2f", chunk.service, chunk.family,
                         chunk.qty, chunk.cost)
            elif status == "skip":
                summary["skipped"].append((chunk, info))
                log.warning("skipped svc=%s qty=%s: %s", chunk.service, chunk.qty, info)
            else:
                summary["failed"].append((chunk, info))
                summary["errors"].append(f"svc={chunk.service} qty={chunk.qty}: {info}")
                log.error("FAILED svc=%s qty=%s: %s", chunk.service, chunk.qty, info)

    summary["cost"] = round(summary["cost"], 2)
    summary["remaining_budget"] = guard.remaining()
    return summary


def _place_with_jitter(place, chunk, jitter):
    if jitter:
        time.sleep(random.uniform(0, jitter))
    return place(chunk)
