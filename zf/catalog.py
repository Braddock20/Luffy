"""Service catalog for zefame's YouTube family.

`bundled_catalog()` is a snapshot taken from https://zefame.com/services
(2026-11-30).  It is the offline fallback and it also carries the metadata the
panel does not expose through the API (family, lead time, what the service
actually demands from you while it runs).

When an API key is present the planner calls `action=services` and merges the
live min/max/rate/refill values over this snapshot, so the tool follows the
panel when prices or caps move.
"""

from __future__ import annotations

import json
import urllib.request

# family -> human label
FAMILIES = {
    "views": "Video views",
    "likes": "Video likes",
    "subs": "Channel subscribers",
    "watch_time": "Watch time (hours)",
    "comments": "Custom comments",
    "comment_likes": "Comment likes",
    "live_views": "Live-stream viewers",
}

# link_kind: which kind of URL the service needs
LINK_KIND = {
    "views": "video",
    "likes": "video",
    "subs": "channel",
    "watch_time": "video",
    "comments": "video",
    "comment_likes": "comment",
    "live_views": "live",
}

# lead = how long the panel needs before the delivery curve starts.
# It decides wave order: the slowest clock starts first.
CATALOG = [
    # ---------------------------------------------------------- video views
    dict(id=616, name="Youtube Video Views | Max 500K | Rapide", family="views",
         rate=2.25, min=100, max=500_000, refill=False, lead_h=0.2,
         runs=True, note="fastest views tier, no refill (count decays, top-up via re-order)"),
    dict(id=1003, name="Youtube Video Views | Min 500 | Rapide", family="views",
         rate=3.06, min=500, max=1_000_000, refill=True, lead_h=0.5,
         runs=True, note="lifetime refill, min 500"),
    dict(id=1002, name="Youtube Video Views | Min 1K | Rapide", family="views",
         rate=2.80, min=1_000, max=1_000_000, refill=True, lead_h=0.5,
         runs=True, note="lifetime refill, min 1k"),
    dict(id=803, name="Youtube Video Views | Min 3K | Rapide", family="views",
         rate=2.50, min=3_000, max=100_000_000, refill=True, lead_h=0.5,
         runs=True, note="lifetime refill, min 3k"),
    dict(id=804, name="Youtube Video Views | Min 5K | Rapide", family="views",
         rate=2.37, min=5_000, max=100_000_000, refill=True, lead_h=0.5,
         runs=True, note="lifetime refill, min 5k"),
    dict(id=772, name="Youtube Video Views | Min 10K | Rapide", family="views",
         rate=2.05, min=10_000, max=100_000_000, refill=True, lead_h=0.5,
         runs=True, note="lifetime refill, min 10k"),
    dict(id=770, name="Youtube Video Views | Min 20K | Rapide", family="views",
         rate=1.99, min=20_000, max=100_000_000, refill=True, lead_h=0.5,
         runs=True, note="lifetime refill, min 20k"),
    dict(id=769, name="Youtube Video Views | Min 30K | Rapide", family="views",
         rate=1.87, min=30_000, max=100_000_000, refill=True, lead_h=0.5,
         runs=True, note="lifetime refill, min 30k"),
    dict(id=768, name="Youtube Video Views | Min 40K | Rapide", family="views",
         rate=1.84, min=40_000, max=100_000_000, refill=True, lead_h=0.5,
         runs=True, note="lifetime refill, min 40k"),
    dict(id=767, name="Youtube Video Views | Max 500K | Rapide", family="views",
         rate=1.38, min=500_000, max=100_000_000, refill=True, lead_h=1.0,
         runs=True, note="best price per 1k for volume buys"),
    dict(id=766, name="Youtube Video Views | Max 3M | Rapide", family="views",
         rate=1.35, min=3_000_000, max=100_000_000, refill=True, lead_h=1.5,
         runs=True, note="cheapest views tier, min 3M"),
    # ------------------------------------------------------------ video likes
    dict(id=617, name="Youtube Likes | Max 100K | Rapide", family="likes",
         rate=1.85, min=10, max=100_000, refill=True, lead_h=0.3,
         runs=True, note="20-30% loss, lifetime refill"),
    # ------------------------------------------------------ channel subscribers
    dict(id=756, name="YouTube Subscribers | Max 20K | Lent", family="subs",
         rate=40.50, min=100, max=20_000, refill=False, lead_h=24.0,
         runs=False,
         note="SLOW. Requires a >=1 min video published on the channel during the "
              "treatment window, otherwise the order is auto-cancelled"),
    # ------------------------------------------------------------ watch time
    dict(id=1017, name="Youtube Watch Time Hours | Max 4K | Rapide", family="watch_time",
         rate=36.80, min=100, max=4_000, refill=False, lead_h=24.0,
         runs=False,
         note="1 unit = 1 watch hour. Video must be >=60 min and stay public. "
              "Orders start within 24h and the hours are spread over ~7 days"),
    # -------------------------------------------------------------- comments
    dict(id=691, name="YouTube Commentaires Customisés | Max 3K | Rapide", family="comments",
         rate=10.25, min=1, max=10_000, refill=True, lead_h=0.5,
         runs=False, note="needs `comments` text (\\n separated) + comment owner username"),
    dict(id=825, name="YouTube Comment Likes | Max 20K | Rapide", family="comment_likes",
         rate=3.45, min=10, max=20_000, refill=True, lead_h=0.3,
         runs=True, note="link must be a permalink to the comment, not the video"),
    # --------------------------------------------------------- live-stream views
    dict(id=732, name="YouTube Live Streams | 15 Minutes | MAX 50K", family="live_views",
         rate=0.31, min=10, max=50_000, refill=False, lead_h=0.08,
         runs=True, note="live URL, start 0-5 min — the only sub-5-minute delivery on the panel"),
    dict(id=733, name="YouTube Live Streams | 30 Minutes | MAX 50K", family="live_views",
         rate=0.61, min=10, max=50_000, refill=False, lead_h=0.08, runs=True, note=""),
    dict(id=734, name="YouTube Live Streams | 60 Minutes | MAX 50K", family="live_views",
         rate=1.18, min=10, max=50_000, refill=False, lead_h=0.08, runs=True, note=""),
    dict(id=735, name="YouTube Live Streams | 90 Minutes | MAX 50K", family="live_views",
         rate=1.75, min=10, max=50_000, refill=False, lead_h=0.08, runs=True, note=""),
    dict(id=736, name="YouTube Live Streams | 120 Minutes | MAX 50K", family="live_views",
         rate=2.32, min=10, max=50_000, refill=False, lead_h=0.08, runs=True, note=""),
]

# live-stream tier -> duration in minutes, used to pick the service for a stream
LIVE_DURATION = {732: 15, 733: 30, 734: 60, 735: 90, 736: 120}


def bundled_catalog():
    """Return a copy of the snapshot catalog."""
    return [dict(s) for s in CATALOG]


def live_catalog(client):
    """Pull the panel's live service list and merge it onto the snapshot."""
    raw = client.services()
    by_id = {}
    for item in raw or []:
        try:
            sid = int(item.get("service"))
        except (TypeError, ValueError):
            continue
        by_id[sid] = item

    merged = []
    seen = set()
    for snap in CATALOG:
        svc = dict(snap)
        live = by_id.get(snap["id"])
        if live:
            svc["rate"] = _to_float(live.get("rate"), snap["rate"])
            svc["min"] = _to_int(live.get("min"), snap["min"])
            svc["max"] = _to_int(live.get("max"), snap["max"])
            svc["refill"] = bool(live.get("refill", snap["refill"]))
            svc["live_name"] = live.get("name", snap["name"])
            svc["live_category"] = live.get("category", "")
        seen.add(snap["id"])
        merged.append(svc)

    # services on the panel we do not know yet (new YouTube tiers, etc.)
    for sid, live in by_id.items():
        if sid in seen:
            continue
        name = str(live.get("name", ""))
        if "youtube" not in name.lower():
            continue
        family = "views" if "view" in name.lower() else "other"
        merged.append(
            dict(
                id=sid,
                name=name,
                live_name=name,
                family=family,
                rate=_to_float(live.get("rate"), 0.0),
                min=_to_int(live.get("min"), 1),
                max=_to_int(live.get("max"), 1_000_000),
                refill=bool(live.get("refill", False)),
                lead_h=1.0,
                runs=True,
                note="discovered from the live panel catalog",
            )
        )
    return merged


STORE_CATALOG_URL = "https://zefame.store/services-api.php?lang=en"


def store_catalog(timeout=25):
    """Keyless live catalogue (the one their own upsell widget reads).

    Returns the YouTube rows as [{id, name, rate, min, max, category, detail}].
    No API key, no account - plain GET.
    """
    req = urllib.request.Request(STORE_CATALOG_URL, headers={"User-Agent": "zf-bomb/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    out = []
    for cat in data or []:
        cname = str(cat.get("c", ""))
        if "youtube" not in cname.lower():
            continue
        for svc in cat.get("s") or []:
            try:
                out.append({
                    "id": int(svc.get("id")),
                    "name": svc.get("n", ""),
                    "rate": float(svc.get("r") or 0),
                    "min": int(svc.get("min") or 1),
                    "max": int(svc.get("max") or 1),
                    "category": cname,
                    "detail": svc.get("d", ""),
                })
            except (TypeError, ValueError):
                continue
    return out


def merge_sources(snapshot, store=None, panel=None):
    """Intersect every source we can see, so we never order a quantity the
    panel would reject.

    min = the highest minimum any source states, max = the lowest maximum any
    source states.  The panel's own `services` action wins on price; the
    keyless catalogue fills in when there is no key.
    """
    by_id = {s["id"]: dict(s) for s in snapshot}

    def apply(rows, price_authoritative):
        for row in rows or []:
            sid = int(row.get("id") or 0)
            if not sid:
                continue
            cur = by_id.get(sid)
            if cur is None:
                cur = dict(id=sid, name=row.get("name", ""), family=row.get("family", "views"),
                           rate=row.get("rate") or 0.0, min=row.get("min") or 1,
                           max=row.get("max") or 1000000, refill=False, lead_h=1.0,
                           runs=True, note="discovered from a live catalogue")
                by_id[sid] = cur
            orig_min = int(cur.get("min") or 1)
            orig_max = int(cur.get("max") or 1000000)
            lo = int(row.get("min") or orig_min)
            hi = int(row.get("max") or orig_max)
            cur["min"] = max(orig_min, lo)
            cur["max"] = min(orig_max, hi)
            if cur["min"] > cur["max"]:
                # the sources leave no legal window together -> keep the ordering
                # page's own limits, which is the catalogue that actually accepts
                # orders
                cur["min"], cur["max"] = orig_min, orig_max
            if row.get("rate"):
                if price_authoritative or not cur.get("rate"):
                    cur["rate"] = float(row["rate"])
            if row.get("name") and row.get("name") != cur.get("name"):
                cur["live_name"] = row["name"]

    apply(panel, True)
    apply(store, False)
    return [by_id[k] for k in sorted(by_id)]


def by_family(catalog, family):
    return [s for s in catalog if s.get("family") == family]


def _to_float(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value, default):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default
