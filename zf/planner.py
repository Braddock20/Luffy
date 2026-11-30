"""Campaign planner.

Turns "I want N views / likes / subs / watch hours on this link" into a list
of concrete panel orders.

Design rules (these are what make the panel's limits stop mattering):

* every order stays inside the service's documented min/max -> no single order
  can be rejected for being too big or too small;
* a target that exceeds one order's ceiling is split into several parallel
  orders, so the ceiling stops being a ceiling;
* the cheapest tier that can legally carry the quantity wins, so the same
  target costs less (e.g. 3M+ view tier is 1.35/1k vs 2.25/1k on the 100-min
  tier);
* families with a long clock (watch time ~7 days, subscribers slow) are placed
  in wave 0 so their clock starts first, everything else follows;
* `runs`/`interval` shape the delivery curve, so the same order can be dumped
  at once or drip-fed;
* a hard budget ceiling trims by priority instead of overspending.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict

from . import catalog as cat

PACE = {
    "instant": {"runs": 1, "interval": None, "concurrency": 12, "jitter": 0.0, "wave_delay": 0},
    "balanced": {"runs": 6, "interval": 20, "concurrency": 6, "jitter": 1.5, "wave_delay": 2},
    "organic": {"runs": 12, "interval": 45, "concurrency": 3, "jitter": 6.0, "wave_delay": 15},
}

# families in the order they are protected when the budget is tight
# (first = protected longest; the least protected is cut first)
DEFAULT_PRIORITY = ["views", "likes", "live_views", "comments", "subs", "watch_time"]

# wave index = launch order (slowest clock first)
WAVE = {"watch_time": 0, "subs": 0, "live_views": 0, "views": 1, "likes": 2,
        "comments": 3, "comment_likes": 3}


@dataclass
class Chunk:
    service: int
    service_name: str
    family: str
    qty: int
    link: str
    wave: int = 0
    cost: float = 0.0
    runs: int | None = None
    interval: int | None = None
    comments: str | None = None
    username: str | None = None
    notes: list = field(default_factory=list)

    def as_dict(self):
        d = asdict(self)
        d["notes"] = list(self.notes)
        return d


@dataclass
class Plan:
    name: str = "campaign"
    pace: str = "balanced"
    chunks: list = field(default_factory=list)
    trimmed: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    budget_eur: float | None = None

    @property
    def total_cost(self):
        return round(sum(c.cost for c in self.chunks), 2)

    @property
    def exact_cost(self):
        """Unrounded cost, used for budget decisions."""
        return round(sum(c.cost for c in self.chunks), 4)

    @property
    def waves(self):
        return sorted({c.wave for c in self.chunks})

    def by_wave(self, wave):
        return [c for c in self.chunks if c.wave == wave]

    def as_dict(self):
        return {
            "name": self.name,
            "pace": self.pace,
            "total_cost": self.total_cost,
            "budget_eur": self.budget_eur,
            "waves": self.waves,
            "trimmed": self.trimmed,
            "notes": self.notes,
            "chunks": [c.as_dict() for c in self.chunks],
        }


# --------------------------------------------------------------------- tiers
def _usable(tiers, target):
    """Tiers that may carry `target` in a single order (min <= target)."""
    return [t for t in tiers if t["min"] <= target]


def _best(tiers, prefer_refill=True, prefer_granular=True):
    def key(t):
        return (
            t["rate"],
            0 if (t["refill"] or not prefer_refill) else 1,
            t["min"] if prefer_granular else -t["min"],
        )

    return sorted(tiers, key=key)[0]


def plan_units(target, tiers, prefer_refill=True):
    """Split `target` units across legal orders. Returns [(tier, qty, note)]."""
    if target <= 0 or not tiers:
        return []

    usable = _usable(tiers, target)
    if not usable:
        # target is below every tier's minimum -> the smallest minimum wins and
        # we deliberately over-buy it (the panel would reject anything lower).
        tier = sorted(tiers, key=lambda t: (t["min"], t["rate"]))[0]
        return [(tier, tier["min"], f"target {target} below service minimum {tier['min']}, over-buying")]

    # single order able to carry the whole target?
    covering = [t for t in usable if t["max"] >= target]
    if covering:
        tier = _best(covering, prefer_refill)
        return [(tier, target, "")]

    # otherwise: fill with the cheapest usable tier, then repair the remainder
    tier = _best(usable, prefer_refill)
    out = []
    remaining = target
    while remaining > 0:
        qty = min(tier["max"], remaining)
        if qty < tier["min"]:
            # leftover smaller than this tier's minimum -> find a tier that fits
            small = [t for t in tiers if t["min"] <= remaining]
            if not small:
                # nothing fits: absorb the remainder into the last chunk
                if out:
                    last_t, last_q, last_n = out[-1]
                    out[-1] = (last_t, last_q + remaining, last_n)
                    remaining = 0
                    break
                fallback = sorted(tiers, key=lambda t: (t["min"], t["rate"]))[0]
                out.append((fallback, fallback["min"], "over-buy: remainder below every minimum"))
                remaining = 0
                break
            small_t = _best(small, prefer_refill)
            out.append((small_t, remaining, "remainder served by a lower-minimum tier"))
            remaining = 0
            break
        out.append((tier, qty, "" if len(out) else "split across parallel orders"))
        remaining -= qty
    return out


def _cost(qty, rate):
    return round(qty / 1000.0 * rate, 4)


def _family_targets(spec):
    """Yield (family, target, link, extra) from a link entry."""
    url = spec.get("url") or spec.get("link")
    targets = spec.get("targets") or {}
    for family, target in targets.items():
        if not target:
            continue
        yield family, int(target), url, spec


def _tiers_for(family, catalog, extra=None):
    if family == "views":
        return cat.by_family(catalog, "views")
    if family == "likes":
        return cat.by_family(catalog, "likes")
    if family == "subs":
        return cat.by_family(catalog, "subs")
    if family == "watch_time":
        return cat.by_family(catalog, "watch_time")
    if family == "comments":
        return cat.by_family(catalog, "comments")
    if family == "comment_likes":
        return cat.by_family(catalog, "comment_likes")
    if family == "live_views":
        tiers = cat.by_family(catalog, "live_views")
        extra = extra or {}
        if extra.get("minutes"):
            longer = [t for t in tiers
                      if t["id"] in cat.LIVE_DURATION
                      and cat.LIVE_DURATION[t["id"]] >= int(extra["minutes"])]
            tiers = longer or tiers
        return tiers
    return []


def _build_plan(requests, catalog, pace, name, budget_eur):
    plan = Plan(name=name, pace=pace, budget_eur=budget_eur)
    for family, target, link, extra in requests:
        tiers = _tiers_for(family, catalog, extra)
        if not tiers:
            plan.notes.append(f"no panel service for family {family!r} - skipped")
            continue
        if target <= 0:
            continue
        for tier, qty, note in plan_units(target, tiers, prefer_refill=True):
            chunk = Chunk(
                service=tier["id"],
                service_name=tier.get("live_name") or tier["name"],
                family=family,
                qty=qty,
                link=link,
                wave=WAVE.get(family, 1),
                cost=_cost(qty, tier["rate"]),
                comments=extra.get("text") or extra.get("comments"),
                username=extra.get("username"),
            )
            if tier.get("runs") and PACE[pace]["runs"] and PACE[pace]["runs"] > 1:
                runs = min(PACE[pace]["runs"], max(1, qty // max(1, tier["min"])))
                chunk.runs = runs
                chunk.interval = PACE[pace]["interval"]
            if note:
                chunk.notes.append(note)
            if tier.get("note"):
                chunk.notes.append(tier["note"])
            plan.chunks.append(chunk)
    return plan


def plan_campaign(spec, catalog, budget_eur=None, pace=None, priority=None):
    """Build a full Plan from a campaign spec."""
    pace = pace or spec.get("pace") or "balanced"
    if pace not in PACE:
        raise ValueError(f"unknown pace {pace!r}; use one of {sorted(PACE)}")
    priority = priority or spec.get("priority") or DEFAULT_PRIORITY
    budget_eur = budget_eur if budget_eur is not None else spec.get("budget_eur")

    requests = []  # [family, target, link, extra]

    for entry in spec.get("links", []) or []:
        for family, target, link, extra in _family_targets(entry):
            requests.append([family, target, link, extra])

    live = spec.get("live")
    if live and live.get("url") and live.get("views"):
        requests.append(["live_views", int(live["views"]), live["url"], live])

    for cmt in spec.get("comments", []) or []:
        requests.append(["comments", int(cmt.get("quantity", 1)), cmt.get("url"), cmt])

    name = spec.get("name", "campaign")
    plan = _build_plan(requests, catalog, pace, name, budget_eur)

    if budget_eur is not None and plan.total_cost > budget_eur:
        plan = _fit_budget(requests, plan, catalog, pace, name, budget_eur, priority)

    if not plan.chunks:
        plan.notes.append("plan is empty - nothing to order")
    return plan


def _fit_budget(requests, plan, catalog, pace, name, budget_eur, priority):
    """Shrink the least protected targets until the plan fits the budget.

    Trimming happens at target level and the plan is rebuilt each time, so we
    never end up with shredded half-orders: a reduced target is re-tiered and
    re-chunked cleanly.
    """
    protected = list(priority)
    for fam in cat.FAMILIES:
        if fam not in protected:
            protected.append(fam)
    cut_order = list(reversed(protected))  # least protected first

    requested = {(r[0], r[2]): r[1] for r in requests}
    trim_log = []
    for _ in range(80):
        if plan.exact_cost <= budget_eur:
            break
        over = plan.exact_cost - budget_eur
        victim = None
        for fam in cut_order:
            for idx, req in enumerate(requests):
                if req[0] != fam or req[1] <= 0:
                    continue
                victim = (fam, idx, req)
                break
            if victim:
                break
        if not victim:
            plan.notes.append("budget ceiling reached and nothing left to trim")
            break

        fam, idx, req = victim
        unit_price = _unit_price(plan, fam)
        if unit_price <= 0:
            req[1] = 0
            removed = requested.get((fam, req[2]), 0)
        else:
            drop = max(1, int(over / unit_price))
            drop = min(drop, req[1])
            req[1] -= drop
            removed = drop
        trim_log.append(
            {"family": fam, "removed_qty": removed, "link": req[2],
             "reason": "budget ceiling"}
        )
        plan = _build_plan(requests, catalog, pace, name, budget_eur)
    plan.trimmed = trim_log
    return plan


def _unit_price(plan, family):
    """EUR per unit for a family, from the current plan."""
    qty = sum(c.qty for c in plan.chunks if c.family == family)
    cost = sum(c.cost for c in plan.chunks if c.family == family)
    if qty <= 0:
        return 0.0
    return cost / qty


def describe(plan):
    """Human readable plan summary."""
    lines = []
    lines.append(f"campaign : {plan.name}  (pace={plan.pace})")
    lines.append(f"orders   : {len(plan.chunks)} in {len(plan.waves)} wave(s) {plan.waves}")
    lines.append(f"cost     : {plan.total_cost:.2f} EUR" + (
        f"  / budget {plan.budget_eur:.2f}" if plan.budget_eur is not None else ""))
    lines.append("")
    for wave in plan.waves:
        chunks = plan.by_wave(wave)
        wcost = sum(c.cost for c in chunks)
        lines.append(f"wave {wave}  ({len(chunks)} order(s), {wcost:.2f} EUR)")
        for c in chunks:
            pace = ""
            if c.runs and c.runs > 1:
                pace = f"  runs={c.runs} interval={c.interval}m"
            lines.append(
                f"  [{c.service:>4}] {c.family:<12} qty={c.qty:<10,} {c.cost:>9.2f}  "
                f"{c.service_name}{pace}"
            )
            lines.append(f"          link: {c.link}")
            for n in c.notes:
                lines.append(f"          ! {n}")
        lines.append("")
    if plan.trimmed:
        agg = {}
        for t in plan.trimmed:
            key = (t["family"], t["link"])
            agg[key] = agg.get(key, 0) + t["removed_qty"]
        lines.append("trimmed to fit budget:")
        for (fam, link), qty in agg.items():
            lines.append(f"  - {fam}: -{qty} on {link}")
        lines.append("")
    lines.append("per-family totals:")
    agg = {}
    for c in plan.chunks:
        key = (c.family, c.link)
        row = agg.setdefault(key, {"qty": 0, "cost": 0.0, "orders": 0})
        row["qty"] += c.qty
        row["cost"] += c.cost
        row["orders"] += 1
    for (fam, link), row in sorted(agg.items()):
        lines.append(f"  {fam:<12} {row['qty']:>12,} units  {row['cost']:>9.2f} EUR  "
                     f"{row['orders']} order(s)  {link}")
    for n in plan.notes:
        lines.append(f"note: {n}")
    return "\n".join(lines)
