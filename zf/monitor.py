"""Monitor: keep the promised numbers true.

Three jobs, run in a loop:

1. `refresh_status`  - pull live status for every open order, record how much
   of each order actually landed (delivered = qty - remains).
2. `auto_refill`     - every panel service that supports refill gets refilled
   when it ends up short (this is what makes the 0-20% decay limit moot).
3. `topup`           - if the campaign is still below target, order the gap
   again, cheapest tier first.

That loop is the "the limits do not exist" part: the target is never allowed
to fall back below what you asked for, as long as the budget and the panel's
own fleet allow it.
"""

from __future__ import annotations

import logging

from . import catalog as cat
from .executor import execute_plan
from .planner import plan_campaign

log = logging.getLogger("zf.monitor")

TERMINAL = {"Completed", "Canceled", "Failed"}
REFILLABLE = {"Partial", "Failed", "Canceled", "Error"}


def refresh_status(client, ledger):
    """Update every open order from the panel. Returns a summary dict."""
    orders = ledger.open_orders()
    if not orders:
        return {"checked": 0, "updated": 0, "delivered": 0}

    ids = [int(o["panel_order_id"]) for o in orders]
    summary = {"checked": len(ids), "updated": 0, "delivered": 0, "by_status": {}}

    for i in range(0, len(ids), 100):
        batch = ids[i:i + 100]
        try:
            stats = client.orders_status(batch)
        except Exception as exc:  # noqa: BLE001 - never kill the loop on one bad call
            log.error("status batch failed: %s", exc)
            continue
        by_pid = {int(o["panel_order_id"]): o for o in orders}
        for pid, st in stats.items():
            if not isinstance(st, dict):
                continue
            row = by_pid.get(int(pid))
            if not row:
                continue
            qty = int(row.get("qty") or 0)
            remains = int(st.get("remains") or 0)
            delivered = max(0, qty - remains)
            status = st.get("status") or row.get("status")
            try:
                charge = float(st.get("charge") or row.get("charge") or 0)
            except (TypeError, ValueError):
                charge = row.get("charge") or 0
            try:
                start_count = int(st.get("start_count") or row.get("start_count") or 0)
            except (TypeError, ValueError):
                start_count = row.get("start_count") or 0
            ledger.update_order(
                pid,
                status=status,
                remains=remains,
                delivered=delivered,
                charge=charge,
                start_count=start_count,
            )
            summary["updated"] += 1
            summary["delivered"] += delivered
            summary["by_status"][status] = summary["by_status"].get(status, 0) + 1
    return summary


def auto_refill(client, ledger, catalog=None, dry_run=False):
    """Refill short orders on services that support refill."""
    catalog = catalog or []
    refillable_ids = {s["id"] for s in catalog if s.get("refill")}
    pending = {int(r["panel_order_id"]) for r in ledger.open_refills()}

    done = []
    for order in ledger.orders():
        status = (order.get("status") or "").strip()
        if status not in REFILLABLE:
            continue
        if int(order.get("service") or 0) not in refillable_ids:
            continue
        pid = int(order["panel_order_id"])
        if pid in pending:
            continue
        qty = int(order.get("qty") or 0)
        delivered = int(order.get("delivered") or 0)
        if qty and delivered >= qty:
            continue
        if dry_run:
            log.info("[dry] refill order %s (svc=%s, delivered %s/%s)", pid, order["service"], delivered, qty)
            done.append({"order": pid, "dry": True})
            continue
        try:
            refill_id = client.refill(pid)
        except Exception as exc:  # noqa: BLE001
            log.error("refill failed for %s: %s", pid, exc)
            continue
        if refill_id:
            ledger.add_refill(order["id"], pid, refill_id)
            ledger.update_order(pid, status="Refill pending")
            done.append({"order": pid, "refill": refill_id})
            log.info("refill %s created for order %s", refill_id, pid)
        else:
            log.warning("refill rejected for order %s", pid)
    return done


def check_refills(client, ledger):
    """Advance pending refills; a completed refill restores the full quantity."""
    updated = []
    for r in ledger.open_refills():
        try:
            status = client.refill_status(r["refill_id"])
        except Exception as exc:  # noqa: BLE001
            log.error("refill_status failed: %s", exc)
            continue
        status = status if isinstance(status, str) else (status or {}).get("status", "Pending")
        ledger.update_refill(r["refill_id"], status)
        if status and status.lower() == "completed":
            order = ledger.get_order(r["panel_order_id"])
            if order:
                ledger.update_order(
                    r["panel_order_id"],
                    delivered=int(order.get("qty") or 0),
                    status="Completed (refilled)",
                )
            updated.append(r["panel_order_id"])
            log.info("refill completed for order %s", r["panel_order_id"])
    return updated


def gaps(spec):
    """Target vs delivered, per link and family."""
    out = []
    for entry in spec.get("links", []) or []:
        url = entry.get("url") or entry.get("link")
        for family, target in (entry.get("targets") or {}).items():
            if target:
                out.append((family, url, int(target)))
    live = spec.get("live")
    if live and live.get("url") and live.get("views"):
        out.append(("live_views", live["url"], int(live["views"])))
    return out


def topup(spec, client, ledger, catalog, cfg=None, dry_run=False, group_id=None):
    """Order whatever is missing to reach the target again."""
    cfg = cfg or {}
    missing = []
    for family, url, target in gaps(spec):
        delivered = ledger.delivered_for(url, family)
        effective = ledger.effective_for(url, family)
        gap = target - effective
        if gap <= 0:
            continue
        missing.append({
            "family": family,
            "link": url,
            "target": target,
            "delivered": delivered,
            "promised": ledger.promised_for(url, family),
            "gap": gap,
        })
    if not missing:
        return {"topups": [], "placed": 0}

    mini = {
        "name": spec.get("name", "campaign") + ":topup",
        "pace": cfg.get("pace", spec.get("pace", "balanced")),
        "links": [],
        "live": spec.get("live"),
        "comments": spec.get("comments"),
    }
    for m in missing:
        if m["family"] == "live_views":
            continue
        mini["links"].append({"url": m["link"], "targets": {m["family"]: m["gap"]}})

    if not mini["links"]:
        return {"topups": missing, "placed": 0}

    plan = plan_campaign(
        mini,
        catalog,
        budget_eur=cfg.get("budget_eur", spec.get("budget_eur")),
        pace=mini["pace"],
    )
    result = execute_plan(plan, client, ledger, cfg, dry_run=dry_run, group_id=group_id)
    log.info(
        "topup: %s gap(s) -> %s order(s) placed, %.2f EUR",
        len(missing), len(result["placed"]), result["cost"],
    )
    return {"topups": missing, "placed": len(result["placed"]), "result": result}


def cycle(spec, client, ledger, catalog, cfg=None, dry_run=False, group_id=None):
    """One full maintenance cycle: status -> refills -> top-up."""
    cfg = cfg or {}
    out = {}
    out["status"] = refresh_status(client, ledger)
    out["refills"] = check_refills(client, ledger)
    out["new_refills"] = auto_refill(client, ledger, catalog, dry_run=dry_run)
    if cfg.get("hold", True):
        out["topup"] = topup(spec, client, ledger, catalog, cfg, dry_run=dry_run, group_id=group_id)
    return out
