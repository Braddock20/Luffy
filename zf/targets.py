"""Target registry for the free tier.

A *target* is one link a free service can be pointed at.  Because the panel
scopes every free window per (service, target), the target list IS the
multiplier: N video links = N free view/like windows per cycle.

Pinning: if any target of a (platform, kind) group is pinned, only the pinned
ones are used for the services of that group - "I only want this one video".
"""

from __future__ import annotations

import logging
import time

from . import free_catalog as fc
from .ledger import now

log = logging.getLogger("zf.targets")


class TargetStore:
    def __init__(self, ledger):
        self.ledger = ledger

    # ------------------------------------------------------------------ add
    def add(self, link, platform=None, kind=None, label=None, source="manual",
            pinned=False, enabled=True):
        """Add one link. Returns the row id, or None if the link is not usable."""
        link = (link or "").strip()
        if not link:
            return None
        if platform is None or kind is None:
            platform, kind = fc.classify(link)
        if not platform:
            return None
        tid = None
        for svc in fc.services_for(platform, kind):
            tid = fc.target_id(svc, link)
            if tid:
                break
        with self.ledger.lock:
            cur = self.ledger.conn.execute(
                "SELECT id FROM free_targets WHERE link=? AND platform=? AND kind=?",
                (link, platform, kind),
            )
            row = cur.fetchone()
            if row:
                self.ledger.conn.execute(
                    "UPDATE free_targets SET enabled=?, pinned=?, label=COALESCE(?,label) "
                    "WHERE id=?",
                    (1 if enabled else 0, 1 if pinned else 0, label, row["id"]),
                )
                self.ledger.conn.commit()
                return row["id"]
            cur = self.ledger.conn.execute(
                "INSERT INTO free_targets(platform,kind,link,target_id,label,pinned,enabled,"
                "source,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (platform, kind, link, tid, label or link, 1 if pinned else 0,
                 1 if enabled else 0, source, now()),
            )
            self.ledger.conn.commit()
            return cur.lastrowid

    def add_many(self, links, **kw):
        return [self.add(l, **kw) for l in links if l]

    def discover_youtube(self, channel_url, limit=20, add_channel=True):
        """Auto-discover a YouTube channel's uploads through the public RSS feed."""
        from .preflight import channel_id_for, feed_videos

        cid = channel_id_for(channel_url)
        if not cid:
            return {"error": "could not resolve that channel"}
        videos = feed_videos(cid)
        added = []
        for v in videos[:limit]:
            rid = self.add(f"https://www.youtube.com/watch?v={v['id']}", platform="youtube",
                            kind="video", label=v.get("title"), source="youtube-rss")
            if rid:
                added.append(rid)
        if add_channel:
            cid_row = self.add(channel_url, platform="youtube", kind="profile",
                                label="channel", source="youtube-rss")
            if cid_row:
                added.append(cid_row)
        return {"channel_id": cid, "videos": len(videos), "added": len(added)}

    # ---------------------------------------------------------------- read
    def all(self, platform=None, kind=None):
        q = "SELECT * FROM free_targets"
        args = []
        if platform:
            q += " WHERE platform=?"
            args.append(platform)
        elif kind:
            q += " WHERE kind=?"
            args.append(kind)
        q += " ORDER BY platform, kind, id"
        with self.ledger.lock:
            rows = self.ledger.conn.execute(q, args).fetchall()
        return [dict(r) for r in rows]

    def get(self, row_id):
        with self.ledger.lock:
            row = self.ledger.conn.execute(
                "SELECT * FROM free_targets WHERE id=?", (row_id,)).fetchone()
        return dict(row) if row else None

    # -------------------------------------------------------------- mutate
    def set_pinned(self, row_id, pinned):
        with self.ledger.lock:
            self.ledger.conn.execute(
                "UPDATE free_targets SET pinned=? WHERE id=?", (1 if pinned else 0, row_id))
            self.ledger.conn.commit()

    def set_enabled(self, row_id, enabled):
        with self.ledger.lock:
            self.ledger.conn.execute(
                "UPDATE free_targets SET enabled=? WHERE id=?", (1 if enabled else 0, row_id))
            self.ledger.conn.commit()

    def remove(self, row_id):
        with self.ledger.lock:
            self.ledger.conn.execute("DELETE FROM free_targets WHERE id=?", (row_id,))
            self.ledger.conn.commit()

    def note_check(self, row_id, allowed, message="", next_check=None, status=None):
        with self.ledger.lock:
            self.ledger.conn.execute(
                "UPDATE free_targets SET last_status=?, last_message=?, next_check_at=? WHERE id=?",
                (status or ("open" if allowed else "locked"), message[:200],
                 next_check if next_check is not None else 0, row_id))
            self.ledger.conn.commit()

    def note_claim(self, row_id, delivered=0, ok=True, message=""):
        with self.ledger.lock:
            self.ledger.conn.execute(
                "UPDATE free_targets SET last_claim_at=?, last_status=?, last_message=?,"
                " claims=claims+?, delivered=delivered+? WHERE id=?",
                (time.time(), "claimed" if ok else "failed", message[:200],
                 1 if ok else 0, int(delivered or 0), row_id))
            self.ledger.conn.commit()

    # ------------------------------------------------------------ selection
    def for_service(self, service):
        """Targets that may be used for this service, in rotation order.

        Pinned targets win outright; otherwise the least recently claimed
        target goes first so the rotation is fair.
        """
        rows = [r for r in self.all(platform=service["platform"]) if r["enabled"]]
        kinds = service.get("kinds") or (service["kind"],)
        rows = [r for r in rows if r["kind"] in kinds]
        pinned = [r for r in rows if r["pinned"]]
        pool = pinned or rows
        return sorted(pool, key=lambda r: (r.get("last_claim_at") or 0, r["id"]))

    def stats(self):
        out = {}
        for r in self.all():
            key = f"{r['platform']}:{r['kind']}"
            entry = out.setdefault(key, {"targets": 0, "pinned": 0, "claims": 0, "delivered": 0})
            entry["targets"] += 1
            entry["pinned"] += 1 if r["pinned"] else 0
            entry["claims"] += r.get("claims") or 0
            entry["delivered"] += r.get("delivered") or 0
        return out
