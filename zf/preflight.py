"""Preflight: check a campaign against the real channel BEFORE spending money.

No API key, no panel calls, no orders - this only reads YouTube.

Every zefame service has a precondition that the panel enforces by cancelling
the order (and keeping the money):

* views / likes / comments -> the video must be public
* subscribers (756)        -> a video of >= 1 minute must be public on the
                              channel during the whole treatment window
* watch time (1017)        -> the video must be >= 60 minutes and stay public
* live viewers (732-736)   -> the stream must be live right now
* comment likes (825)      -> needs a permalink to an existing comment

`zf preflight` reads the channel with YouTube's public RSS feed (no key, no
scraping of private data) plus the watch page, and reports per target:
ready / blocked + the exact reason + what the smallest legal order costs.
"""

from __future__ import annotations

import html
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("zf.preflight")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/125.0 Safari/537.36")

MIN_SUBS_VIDEO_SECONDS = 60     # panel rule for service 756
MIN_WATCH_TIME_SECONDS = 3600   # panel rule for service 1017


def _get(url, timeout=30):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept-Language": "en-US,en;q=0.9",
        "Cookie": "CONSENT=YES+cb.20210328-17-p0.en+FX+667; SOCS=CAI",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return ""
    except Exception as exc:  # noqa: BLE001
        log.warning("fetch failed %s: %s", url, exc)
        return ""


def channel_id_for(url):
    """Resolve a channel handle/URL to its UC... id."""
    page = _get(url if url.startswith("http") else f"https://{url}")
    for pat in (r'"channelId":"(UC[\w-]{22})"', r'channel/(UC[\w-]{22})',
                r'"externalId":"(UC[\w-]{22})"'):
        m = re.search(pat, page)
        if m:
            return m.group(1)
    return None


def subscriber_count(url):
    page = _get(url if url.startswith("http") else f"https://{url}")
    m = re.search(r'"contentMetadataViewModel":(.{0,4000})', page, re.S)
    if m:
        n = re.search(r'"content":"([\d.,KMB\s]+)\s+subscribers"', m.group(1))
        if n:
            return n.group(1).strip()
    m = re.search(r'"subscriberCountText":\{[^}]*"simpleText":"([^"]+)"', page)
    if m:
        return m.group(1)
    m = re.search(r'"content":"([\d.,KMB\s]+)\s+subscribers"', page)
    return m.group(1).strip() if m else None


def feed_videos(channel_id):
    """Public uploads from the channel's RSS feed."""
    if not channel_id:
        return []
    xml = _get(f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}")
    out = []
    for entry in re.findall(r"<entry>(.*?)</entry>", xml, re.S):
        vid = re.search(r"<yt:videoId>([\w-]{11})</yt:videoId>", entry)
        title = re.search(r"<title>(.*?)</title>", entry, re.S)
        pub = re.search(r"<published>(.*?)</published>", entry)
        if vid:
            out.append({
                "id": vid.group(1),
                "title": html.unescape(title.group(1)) if title else "",
                "published": pub.group(1)[:10] if pub else "",
            })
    return out


def video_info(video_id):
    """Duration / view count / live state for one public video."""
    page = _get(f"https://www.youtube.com/watch?v={video_id}")
    if not page:
        return None
    if "Video unavailable" in page or "This video is private" in page:
        return {"available": False}
    m = re.search(r"ytInitialPlayerResponse\s*=\s*(\{.*?\});", page, re.S)
    info = {"available": True, "id": video_id}
    if m:
        try:
            data = json.loads(m.group(1))
            details = data.get("videoDetails") or {}
            info["title"] = details.get("title")
            info["lengthSeconds"] = int(details.get("lengthSeconds") or 0)
            info["viewCount"] = int(details.get("viewCount") or 0)
            info["isLive"] = bool(details.get("isLiveContent"))
            info["isPrivate"] = details.get("isPrivate", False)
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
    micro = re.search(r'"microformat".*?"publishDate":"([^"]+)"', page, re.S)
    if micro:
        info["published"] = micro.group(1)
    if "viewCount" not in info:
        vc = re.search(r'"viewCount":"(\d+)"', page)
        if vc:
            info["viewCount"] = int(vc.group(1))
    if "lengthSeconds" not in info:
        ls = re.search(r'"lengthSeconds":"(\d+)"', page)
        if ls:
            info["lengthSeconds"] = int(ls.group(1))
    return info


def _video_id_from(url):
    if not url:
        return None
    m = re.search(r"(?:v=|youtu\.be/|/shorts/|/live/)([\w-]{11})", url)
    return m.group(1) if m else None


def _channel_of(spec):
    """The channel this campaign belongs to (subs link wins)."""
    if spec.get("channel"):
        return spec["channel"]
    for entry in spec.get("links", []) or []:
        if "subs" in (entry.get("targets") or {}):
            return entry.get("url") or entry.get("link")
    return None


def resolve_links(spec):
    """Replace `@latest` / `@latest:N` link placeholders with real video URLs.

    Lets the campaign file stay valid as the channel publishes: every run
    resolves the newest public uploads from the channel's RSS feed.
    """
    channel = _channel_of(spec)
    if not channel:
        return spec
    out = dict(spec)
    links = []
    for entry in spec.get("links", []) or []:
        url = entry.get("url") or entry.get("link") or ""
        m = re.match(r"^@latest(?::(\d+))?$", url.strip())
        if not m:
            links.append(entry)
            continue
        count = max(1, int(m.group(1) or 1))
        cid = channel_id_for(channel)
        videos = feed_videos(cid)
        if not videos:
            log.warning("@latest could not be resolved: no public videos on %s", channel)
            links.append(entry)
            continue
        for v in videos[:count]:
            new = dict(entry)
            new["url"] = f"https://www.youtube.com/watch?v={v['id']}"
            links.append(new)
    out["links"] = links
    free = out.get("free")
    if isinstance(free, dict):
        free = dict(free)
        cid = channel_id_for(channel)
        videos = feed_videos(cid)
        for key, val in list(free.items()):
            link = val.get("link") if isinstance(val, dict) else val
            if not isinstance(link, str) or not link.strip().startswith("@"):
                continue
            if not videos:
                continue
            if link.strip() == "@all":
                # the free windows are per target - every public video gets its own
                free[key] = {"links": [f"https://www.youtube.com/watch?v={v['id']}" for v in videos]}
            else:
                if isinstance(val, dict):
                    val = dict(val)
                    val["link"] = f"https://www.youtube.com/watch?v={videos[0]['id']}"
                    free[key] = val
                else:
                    free[key] = f"https://www.youtube.com/watch?v={videos[0]['id']}"
        out["free"] = free
    live = out.get("live")
    if isinstance(live, dict) and str(live.get("url", "")).startswith("@latest"):
        cid = channel_id_for(channel)
        videos = feed_videos(cid)
        if videos:
            live = dict(live)
            live["url"] = f"https://www.youtube.com/live/{videos[0]['id']}"
            out["live"] = live
    return out


def check_campaign(spec, catalog=None):
    """Validate every target in a campaign spec. Returns a report dict."""
    from . import catalog as cat

    catalog = catalog or cat.bundled_catalog()
    report = {"channel": {}, "targets": [], "min_spend": {}, "notes": []}

    # ---- channel level -------------------------------------------------
    channel_url = None
    for entry in spec.get("links", []) or []:
        if "subs" in (entry.get("targets") or {}):
            channel_url = entry.get("url")
            break
    if channel_url:
        cid = channel_id_for(channel_url)
        videos = feed_videos(cid)
        report["channel"] = {
            "url": channel_url,
            "channel_id": cid,
            "subscribers": subscriber_count(channel_url),
            "public_videos": len(videos),
            "videos": videos[:15],
        }
        if not videos:
            report["notes"].append(
                "channel has no public videos - views, likes, comments, subscribers "
                "and watch time orders cannot be fulfilled until the first video is public"
            )

    # ---- per target ----------------------------------------------------
    def add(family, url, target, extra, state, reason, service=None, qty_min=None,
            cost_min=None, info=None):
        report["targets"].append({
            "family": family, "link": url, "target": target,
            "state": state, "reason": reason, "service": service,
            "min_order_qty": qty_min, "min_order_cost": cost_min, "info": info or {},
        })

    for entry in spec.get("links", []) or []:
        url = entry.get("url") or entry.get("link")
        targets = entry.get("targets") or {}
        vid = _video_id_from(url)

        for family, target in targets.items():
            if not target:
                continue
            tiers = [s for s in catalog if s["family"] == family]
            svc = _cheapest_starter(tiers)
            qty_min = svc["min"] if svc else None
            cost_min = round(svc["min"] / 1000.0 * svc["rate"], 4) if svc else None

            if family in ("views", "likes", "comments"):
                info = video_info(vid) if vid else None
                if not vid:
                    why = ("@latest could not be resolved - the channel has no public "
                           "video yet" if str(url).startswith("@latest")
                           else "link does not contain a video id")
                    add(family, url, target, None, "blocked", why, svc, qty_min, cost_min)
                elif info is None or not info.get("available"):
                    add(family, url, target, None, "blocked",
                        "video is not public (private, removed or age restricted)",
                        svc, qty_min, cost_min, info)
                elif info.get("isPrivate"):
                    add(family, url, target, None, "blocked", "video is private",
                        svc, qty_min, cost_min, info)
                else:
                    add(family, url, target, None, "ready",
                        f"public video, {info.get('viewCount', 0):,} views, "
                        f"{info.get('lengthSeconds', 0)}s", svc, qty_min, cost_min, info)

            elif family == "subs":
                cid = report["channel"].get("channel_id")
                videos = feed_videos(cid) if cid else []
                long_enough = [v for v in videos]
                if not videos:
                    add(family, url, target, None, "blocked",
                        "service 756 needs a >=1 min video public on the channel during "
                        "treatment - the channel has no public videos yet",
                        svc, qty_min, cost_min)
                else:
                    add(family, url, target, None, "ready",
                        f"{len(videos)} public video(s) on the channel - keep one up "
                        f"for the whole treatment window", svc, qty_min, cost_min,
                        {"videos": long_enough})

            elif family == "watch_time":
                info = video_info(vid) if vid else None
                if not vid or not info or not info.get("available"):
                    add(family, url, target, None, "blocked",
                        "watch time needs a public video", svc, qty_min, cost_min, info)
                elif info.get("lengthSeconds", 0) < MIN_WATCH_TIME_SECONDS:
                    add(family, url, target, None, "blocked",
                        f"service 1017 needs a video of >= 60 min, this one is "
                        f"{info.get('lengthSeconds', 0)}s",
                        svc, qty_min, cost_min, info)
                else:
                    add(family, url, target, None, "ready",
                        f"{info.get('lengthSeconds', 0)}s video, must stay public for "
                        f"~7 days", svc, qty_min, cost_min, info)

            elif family == "comment_likes":
                add(family, url, target, None, "manual",
                    "needs a permalink to an existing comment (click the timestamp)",
                    svc, qty_min, cost_min)

    live = spec.get("live")
    if live and live.get("url"):
        vid = _video_id_from(live["url"])
        info = video_info(vid) if vid else None
        svc = _cheapest_starter([s for s in catalog if s["family"] == "live_views"])
        if info and info.get("isLive"):
            add("live_views", live["url"], live.get("views"), live, "ready",
                "stream is live - order now, delivery starts in 0-5 min", svc,
                svc["min"] if svc else None,
                round(svc["min"] / 1000.0 * svc["rate"], 4) if svc else None, info)
        else:
            add("live_views", live["url"], live.get("views"), live, "blocked",
                "no live stream running right now - live viewers only deliver during "
                "the stream", svc, svc["min"] if svc else None,
                round(svc["min"] / 1000.0 * svc["rate"], 4) if svc else None, info)

    for cmt in spec.get("comments", []) or []:
        vid = _video_id_from(cmt.get("url"))
        info = video_info(vid) if vid else None
        svc = _cheapest_starter([s for s in catalog if s["family"] == "comments"])
        if info and info.get("available"):
            add("comments", cmt.get("url"), cmt.get("quantity"), cmt, "ready",
                f"{info.get('viewCount', 0):,} views on the target video", svc,
                svc["min"] if svc else None,
                round(svc["min"] / 1000.0 * svc["rate"], 4) if svc else None, info)
        else:
            add("comments", cmt.get("url"), cmt.get("quantity"), cmt, "blocked",
                "the video for the comments is not public", svc,
                svc["min"] if svc else None,
                round(svc["min"] / 1000.0 * svc["rate"], 4) if svc else None, info)

    # ---- cheapest possible test of each family -------------------------
    for fam in cat.FAMILIES:
        svc = _cheapest_starter([s for s in catalog if s["family"] == fam])
        if svc:
            report["min_spend"][fam] = {
                "service": svc["id"], "qty": svc["min"],
                "cost": round(svc["min"] / 1000.0 * svc["rate"], 4),
            }
    return report


def _cheapest_starter(tiers):
    """The cheapest legal order of a family (smallest minimum that costs least)."""
    if not tiers:
        return None
    return min(tiers, key=lambda s: s["min"] / 1000.0 * s["rate"])


def describe(report):
    lines = []
    ch = report.get("channel") or {}
    if ch:
        lines.append(f"channel   : {ch.get('url')}")
        lines.append(f"  id      : {ch.get('channel_id')}")
        lines.append(f"  subs    : {ch.get('subscribers')}")
        lines.append(f"  uploads : {ch.get('public_videos')} public video(s)")
        for v in (ch.get("videos") or [])[:10]:
            lines.append(f"     - {v['id']}  {v['published']}  {v['title'][:60]}")
        lines.append("")
    lines.append(f"{'family':<13} {'state':<8} {'min order':>10} {'cost':>8}  reason")
    for t in report["targets"]:
        cost = f"{t['min_order_cost']:.4f}" if t.get("min_order_cost") is not None else "-"
        lines.append(f"{t['family']:<13} {t['state']:<8} {str(t.get('min_order_qty') or '-'):>10} "
                     f"{cost:>8}  {t['reason']}")
    lines.append("")
    lines.append("cheapest legal order per family (the smoke-test menu):")
    total = 0.0
    for fam, row in sorted(report["min_spend"].items()):
        total += row["cost"]
        lines.append(f"  {fam:<13} svc {row['service']:<5} {row['qty']:>8,} units  {row['cost']:>8.4f} EUR")
    lines.append(f"  {'TOTAL':<13} {'':<9} {'':>8}  {total:>8.4f} EUR")
    for n in report.get("notes", []):
        lines.append(f"note: {n}")
    return "\n".join(lines)
