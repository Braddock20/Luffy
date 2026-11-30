"""zf - zefame YouTube campaign bot.

    zf doctor                      check key, panel reachability, balance
    zf preflight campaign.json     is every target orderable right now?
    zf free list                   the free tier: views / likes / subs
    zf free status [campaign]      is a free window open right now?
    zf free claim --service subs --link URL
    zf services                    show the YouTube service catalog
    zf plan campaign.json          show what would be ordered (and its cost)
    zf run campaign.json           place the orders now
    zf status                      live status of every open order
    zf refill                      refill short orders
    zf topup campaign.json         order the missing amount
    zf watch campaign.json         loop: status -> refill -> top-up
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time

from . import config as cfgmod
from . import monitor
from . import preflight
from . import free_api
from . import free_claim
from . import free_catalog as _fc

def fc_classify(link):
    return _fc.classify(link)

def free_claim_device():
    return free_claim.device_uuid()
from .api import FakeClient, ZefameClient, ZefameError
from .executor import execute_plan
from .ledger import Ledger
from .planner import describe, plan_campaign

log = logging.getLogger("zf")


def _client(args, dry_run=False):
    if dry_run:
        return FakeClient()
    key = args.key or cfgmod.api_key()
    if not key:
        raise SystemExit(
            "no API key: set ZEFAME_API_KEY (or put it in .env) - "
            "get it from the zefame panel under My Account"
        )
    return ZefameClient(key)


def _ledger(args, cfg):
    return Ledger(args.db or cfg.get("db") or "./data/zefame.db")


def _group(spec):
    return spec.get("name") or "default"


# --------------------------------------------------------------------- cmds
def cmd_services(args):
    key = args.key or cfgmod.api_key()
    client = ZefameClient(key) if key else None
    catalog = cfgmod.resolve_catalog(client, use_live=args.live)
    rows = [s for s in catalog if not args.family or s["family"] == args.family]
    print(f"{'id':>6}  {'family':<12} {'rate/1k':>8} {'min':>10} {'max':>14}  refill  name")
    for s in rows:
        print(f"{s['id']:>6}  {s['family']:<12} {s['rate']:>8.2f} {s['min']:>10,} "
              f"{s['max']:>14,}  {'yes' if s.get('refill') else 'no':<6}  {s.get('live_name') or s['name']}")
    source = "snapshot"
    if args.live:
        source = "panel + keyless catalogue" if client else "keyless live catalogue"
    print(f"\n{len(rows)} service(s)  [{source}]")
    if args.live:
        print("min/max are the intersection of every source - never order outside it")
    return 0


def cmd_plan(args):
    spec = preflight.resolve_links(cfgmod.load_spec(args.campaign))
    client = _client(args, dry_run=True)
    catalog = cfgmod.resolve_catalog(client, use_live=True)
    plan = plan_campaign(spec, catalog, budget_eur=args.budget, pace=args.pace)
    print(describe(plan))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(plan.as_dict(), fh, indent=2)
        print(f"plan written to {args.json}")
    return 0


def cmd_run(args):
    spec = preflight.resolve_links(cfgmod.load_spec(args.campaign))
    cfg = cfgmod.settings(spec, {"budget_eur": args.budget, "pace": args.pace})
    client = _client(args, dry_run=args.dry_run)
    catalog = cfgmod.resolve_catalog(client, use_live=not args.dry_run)
    plan = plan_campaign(spec, catalog, budget_eur=cfg["budget_eur"], pace=cfg["pace"])
    print(describe(plan))
    if not args.yes and not args.dry_run:
        print("refusing to place orders without --yes")
        return 2
    ledger = _ledger(args, cfg)
    group = _group(spec)
    ledger.save_campaign(group, spec.get("name", group), json.dumps(spec))
    result = execute_plan(plan, client, ledger, cfg, dry_run=args.dry_run, group_id=group)
    print()
    print(f"placed   : {len(result['placed'])}")
    print(f"skipped  : {len(result['skipped'])}")
    print(f"failed   : {len(result['failed'])}")
    print(f"cost     : {result['cost']:.2f} EUR")
    for chunk, err in result["failed"]:
        print(f"  ! {chunk.family} svc={chunk.service} qty={chunk.qty}: {err}")
    return 1 if result["failed"] else 0


def cmd_status(args):
    client = _client(args, dry_run=False)
    ledger = _ledger(args, cfgmod.settings())
    summary = monitor.refresh_status(client, ledger)
    print(f"checked {summary['checked']} open order(s), {summary['updated']} updated, "
          f"{summary['delivered']} unit(s) delivered")
    for status, count in summary["by_status"].items():
        print(f"  {status}: {count}")
    print()
    print(f"{'order':>8}  {'family':<12} {'qty':>9} {'deliv':>9} {'status':<16} link")
    for o in ledger.orders():
        print(f"{o['panel_order_id']:>8}  {o['family']:<12} {o['qty'] or 0:>9,} "
              f"{o.get('delivered') or 0:>9,} {(o.get('status') or ''):<16} {o['link']}")
    print(f"\nspend today: {ledger.spend_today():.2f} EUR   total: {ledger.spend_total():.2f} EUR")
    return 0


def cmd_refill(args):
    client = _client(args, dry_run=False)
    catalog = cfgmod.resolve_catalog(client, use_live=True)
    ledger = _ledger(args, cfgmod.settings())
    done = monitor.auto_refill(client, ledger, catalog, dry_run=args.dry_run)
    print(f"refill created for {len(done)} order(s)")
    for d in done:
        print(f"  order {d['order']}: {d}")
    return 0


def cmd_topup(args):
    spec = preflight.resolve_links(cfgmod.load_spec(args.campaign))
    cfg = cfgmod.settings(spec, {"budget_eur": args.budget, "pace": args.pace})
    client = _client(args, dry_run=args.dry_run)
    catalog = cfgmod.resolve_catalog(client, use_live=not args.dry_run)
    ledger = _ledger(args, cfg)
    result = monitor.topup(spec, client, ledger, catalog, cfg, dry_run=args.dry_run, group_id=_group(spec))
    if not result["topups"]:
        print("nothing missing - every target is fully delivered")
        return 0
    for m in result["topups"]:
        print(f"gap: {m['family']} {m['link']} -> {m['gap']} of {m['target']} missing "
              f"(delivered {m['delivered']})")
    print(f"orders placed: {result['placed']}")
    return 0


def cmd_watch(args):
    spec = preflight.resolve_links(cfgmod.load_spec(args.campaign))
    cfg = cfgmod.settings(spec, {"budget_eur": args.budget, "pace": args.pace})
    client = _client(args, dry_run=args.dry_run)
    catalog = cfgmod.resolve_catalog(client, use_live=not args.dry_run)
    ledger = _ledger(args, cfg)
    group = _group(spec)
    ledger.save_campaign(group, spec.get("name", group), json.dumps(spec))
    interval = max(30, int(cfg["interval_sec"]))
    log.info("watch loop started: every %ss, budget=%s, pace=%s, hold=%s",
             interval, cfg["budget_eur"], cfg["pace"], cfg["hold"])
    while True:
        try:
            out = monitor.cycle(spec, client, ledger, catalog, cfg,
                                 dry_run=args.dry_run, group_id=group)
            log.info("cycle: %s", json.dumps(out.get("status", {}), default=str))
        except Exception as exc:  # noqa: BLE001 - the loop must survive anything
            log.error("cycle failed: %s", exc, exc_info=True)
        for _ in range(interval):
            time.sleep(1)


def cmd_preflight(args):
    spec = preflight.resolve_links(cfgmod.load_spec(args.campaign))
    catalog = cfgmod.resolve_catalog(None, use_live=False)
    report = preflight.check_campaign(spec, catalog)
    print(preflight.describe(report))
    blocked = [t for t in report["targets"] if t["state"] == "blocked"]
    if blocked:
        print(f"\n{len(blocked)} target(s) blocked - fix those before spending.")
        return 1
    print("\nall targets ready.")
    return 0


# --------------------------------------------------------------- free tier
def _free_targets(spec):
    """[(service_key, link)] from the campaign file's `free` block.

    A service may point at one link or at a list of links (`{"links": [...]}`),
    which is how you run the free tier across every video of a channel - the
    panel scopes each free window per target.
    """
    out = []
    for key, val in (spec.get("free") or {}).items():
        if isinstance(val, str):
            out.append((key, val))
        elif isinstance(val, dict):
            links = val.get("links")
            if isinstance(links, list):
                out.extend((key, l) for l in links if l)
            elif val.get("link"):
                out.append((key, val["link"]))
    return out


def cmd_free_list(args):
    rows = free_api.youtube_free()
    print(f"{'id':>4} {'service':<16} {'per claim':>10} {'every':>7} {'status':<8} page")
    for r in rows:
        print(f"{r['id']:>4} {r['key']:<16} {r['quantity']:>10} {r['timer']:>7} "
              f"{('open' if r.get('available') else 'closed'):<8} {r.get('url')}")
    print("\nOne attempt per device per window - a refused attempt still burns it.")
    return 0


def _resolved_free_link(spec, key, fallback):
    """Pick the right link for this service out of the resolved free block."""
    val = (spec.get("free") or {}).get(key)
    if isinstance(val, dict):
        links = val.get("links")
        if isinstance(links, list) and links:
            return fallback if fallback in links else links[0]
        return val.get("link") or fallback
    if isinstance(val, str):
        return val
    return fallback


def cmd_free_status(args):
    spec = cfgmod.load_spec(args.campaign) if args.campaign else {}
    targets = _free_targets(spec)
    if not targets:
        print("no free targets in the campaign file (add a \"free\" block)")
        return 1
    ledger = _ledger(args, cfgmod.settings())
    device = free_claim.device_uuid()
    print(f"device: {device}\n")
    resolved = preflight.resolve_links(spec)
    for key, link in targets:
        link = _resolved_free_link(resolved, key, link)
        if str(link).strip().startswith("@"):
            print(f"{key:<8} {'NO TARGET':<8} - no public video to point at yet "
                  f"(the channel has no public uploads)")
            continue
        st = free_claim.status(key, link, device=device)
        last = ledger.last_free_claim(key, link)
        left = st.get("time_left")
        when = ("ready now" if st.get("allowed")
                else f"locked for {left // 3600}h {(left % 3600) // 60}m" if left else st.get("message"))
        print(f"{key:<8} {'ALLOWED' if st.get('allowed') else 'WAITING':<8} "
              f"{st.get('quantity'):>4} units / {st.get('timer'):<4}  next: {when}")
        print(f"         link   : {link}")
        print(f"         last   : {last['created_at'] if last else 'never'}"
              f"{' -> ' + last['result'] if last else ''}")
        if not st.get("allowed"):
            print(f"         panel  : {st.get('message')}")
    return 0


def cmd_free_claim(args):
    ledger = _ledger(args, cfgmod.settings())
    device = free_claim.device_uuid()
    st = free_claim.status(args.service, args.link, device=device)
    if not st.get("allowed") and not args.force:
        print(f"not allowed yet: {st.get('message')} (next window in "
              f"{(st.get('time_left') or 0) // 3600}h {((st.get('time_left') or 0) % 3600) // 60}m)")
        return 2
    if args.dry_run:
        print(f"dry-run: would claim {args.service} on {args.link} "
              f"({st.get('quantity')} units, window {st.get('timer')})")
        return 0
    res = free_claim.claim(args.service, args.link, device=device,
                            headless=not args.headful,
                            screenshot_dir="./data/claims")
    ledger.add_free_claim(res["service"], args.service, res["link"], device,
                          "ok" if res["ok"] else res.get("state", "error"), res.get("message", ""))
    print(f"{'SUCCESS' if res['ok'] else 'FAILED'} ({res['elapsed']}s): {res.get('message', '')}")
    return 0 if res["ok"] else 1


def cmd_free_probe(args):
    res = free_claim.probe_token(service_key=args.service, headless=not args.headful,
                                  profile_dir=args.profile)
    if res.get("ok"):
        print(f"anti-bot OK: {res.get('message')} - this machine can claim")
        return 0
    print(f"anti-bot refused: {res.get('message')}")
    print("Nothing was ordered and no window was burned.")
    print("Turnstile usually rejects datacenter IPs - run the claimer from a home")
    print("network (a laptop), not from Render or a VPS.")
    return 1


def cmd_free_watch(args):
    spec = cfgmod.load_spec(args.campaign)
    cfg = cfgmod.settings(spec)
    ledger = _ledger(args, cfg)
    device = free_claim.device_uuid()
    targets = _free_targets(spec)
    if not targets:
        print("no free targets in the campaign file")
        return 1
    log.info("free watcher started: %s target(s), every %ss", len(targets), args.interval)
    while True:
        for key, link in targets:
            try:
                st = free_claim.status(key, link, device=device)
                if st.get("allowed"):
                    log.info("%s is open - claiming %s", key, link)
                    res = free_claim.claim(key, link, device=device,
                                           headless=not args.headful,
                                           screenshot_dir="./data/claims")
                    ledger.add_free_claim(res["service"], key, res["link"], device,
                                          "ok" if res["ok"] else res.get("state", "error"),
                                          res.get("message", ""))
                    log.info("%s -> %s", key, "claimed" if res["ok"] else res.get("state"))
                else:
                    log.info("%s locked for %ss", key, st.get("time_left"))
            except Exception as exc:  # noqa: BLE001
                log.error("free watcher error on %s: %s", key, exc, exc_info=True)
        for _ in range(max(60, args.interval)):
            time.sleep(1)
    return 0




# ------------------------------------------------------- free tier: panel
def cmd_serve(args):
    from . import serve as serve_mod

    serve_mod.serve(db=args.db or "./data/zefame.db", port=args.port, host=args.host,
                    headless=not args.headful, poll=args.poll, run_engine=not args.no_engine)
    return 0


def cmd_targets(args):
    from .targets import TargetStore

    ledger = _ledger(args, cfgmod.settings())
    store = TargetStore(ledger)
    if args.targets_cmd == "add":
        link = args.link
        platform, kind = fc_classify(link)
        if platform == "youtube" and kind == "profile" and not args.no_discover:
            res = store.discover_youtube(link, limit=args.limit)
            print(f"discovered {res.get('videos')} public upload(s), added {res.get('added')} target(s)")
            return 0
        rid = store.add(link, platform=platform, kind=kind, pinned=args.pin)
        if not rid:
            print("unrecognised link")
            return 1
        print(f"added target {rid}: {platform}/{kind} {link}")
        return 0
    if args.targets_cmd == "discover":
        res = store.discover_youtube(args.link, limit=args.limit)
        print(res)
        return 0
    if args.targets_cmd == "rm":
        store.remove(args.id)
        print(f"removed target {args.id}")
        return 0
    if args.targets_cmd == "pin":
        store.set_pinned(args.id, not args.off)
        print(f"target {args.id} pinned={not args.off}")
        return 0
    rows = store.all()
    print(f"{'id':>4} {'platform':<11} {'kind':<8} {'pin':>4} {'claims':>7} {'units':>7}  link")
    for r in rows:
        print(f"{r['id']:>4} {r['platform']:<11} {r['kind']:<8} {'*' if r['pinned'] else '':>4} "
              f"{r.get('claims') or 0:>7} {r.get('delivered') or 0:>7}  {r['link']}")
    print(f"\n{len(rows)} target(s)")
    return 0


def cmd_engine(args):
    from .free_claim import make_claimer
    from .free_engine import FreeEngine
    from .targets import TargetStore

    ledger = _ledger(args, cfgmod.settings())
    store = TargetStore(ledger)
    device = free_claim_device()
    claimer = None
    try:
        claimer = make_claimer(profile_dir=args.profile, headless=not args.headful,
                               screenshot_dir="./data/claims")
    except Exception as exc:  # noqa: BLE001
        print(f"claimer unavailable: {exc}")

    class _Client:
        @staticmethod
        def call_raw(params):
            return free_api.call_raw(params)

    engine = FreeEngine(ledger, store, client=_Client(), claimer=claimer, device=device,
                        poll=args.poll, max_claims_per_cycle=args.max_claims)
    if args.once:
        results = engine.tick()
        print(json.dumps(results, indent=2, default=str))
        return 0
    import time as _t

    log.info("engine started: poll=%ss max_claims=%s", engine.poll, engine.max_claims)
    while True:
        res = engine.tick()
        if res:
            log.info("cycle: %s", json.dumps(res, default=str)[:500])
        _t.sleep(max(10, engine.poll))
    return 0




def cmd_doctor(args):
    key = args.key or cfgmod.api_key()
    campaign = getattr(args, "campaign", None)
    print(f"api key       : {'found' if key else 'MISSING'} ({ENV_HINT})")
    print(f"db            : {args.db or os.environ.get(cfgmod.ENV_DB) or './data/zefame.db'}")
    print(f"campaign file : {campaign or os.environ.get(cfgmod.ENV_CAMPAIGN) or 'campaign.json'}")
    if not key:
        return 1
    try:
        client = ZefameClient(key)
        balance = client.balance()
        print(f"panel         : reachable, balance {balance['balance']:.2f} {balance['currency']}")
        services = client.services()
        yt = [s for s in services if "youtube" in str(s.get("name", "")).lower()]
        print(f"services      : {len(services)} total, {len(yt)} YouTube")
        return 0
    except ZefameError as exc:
        print(f"panel         : ERROR {exc}")
        return 1


def cmd_balance(args):
    client = _client(args, dry_run=False)
    balance = client.balance()
    print(f"balance: {balance['balance']:.2f} {balance['currency']}")
    ledger = _ledger(args, cfgmod.settings())
    print(f"spent today : {ledger.spend_today():.2f} EUR")
    print(f"spent total : {ledger.spend_total():.2f} EUR")
    return 0


ENV_HINT = "ZEFAME_API_KEY or .env"


def build_parser():
    p = argparse.ArgumentParser(prog="zf", description="zefame YouTube campaign bot")
    p.add_argument("--key", help="zefame API key (else $ZEFAME_API_KEY)")
    p.add_argument("--db", help="ledger path")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("services", help="show the YouTube service catalog")
    s.add_argument("--family", help="views|likes|subs|watch_time|comments|live_views")
    s.add_argument("--live", action="store_true", help="pull live prices from the panel")
    s.set_defaults(func=cmd_services)

    s = sub.add_parser("plan", help="show the plan and its cost")
    s.add_argument("campaign", nargs="?", default="campaign.json")
    s.add_argument("--budget", type=float)
    s.add_argument("--pace", choices=["instant", "balanced", "organic"])
    s.add_argument("--json", help="write the plan as JSON")
    s.set_defaults(func=cmd_plan)

    s = sub.add_parser("run", help="place the orders")
    s.add_argument("campaign", nargs="?", default="campaign.json")
    s.add_argument("--budget", type=float)
    s.add_argument("--pace", choices=["instant", "balanced", "organic"])
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--yes", action="store_true", help="confirm spending money")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("status", help="live status of open orders")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("refill", help="refill short orders")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_refill)

    s = sub.add_parser("topup", help="order the missing amount")
    s.add_argument("campaign", nargs="?", default="campaign.json")
    s.add_argument("--budget", type=float)
    s.add_argument("--pace", choices=["instant", "balanced", "organic"])
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_topup)

    s = sub.add_parser("watch", help="loop: status -> refill -> top-up")
    s.add_argument("campaign", nargs="?", default="campaign.json")
    s.add_argument("--budget", type=float)
    s.add_argument("--pace", choices=["instant", "balanced", "organic"])
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_watch)

    s = sub.add_parser("free", help="zefame free services (views / likes / subs)")
    fs = s.add_subparsers(dest="free_cmd", required=True)

    f = fs.add_parser("list", help="show the free catalogue")
    f.set_defaults(func=cmd_free_list)

    f = fs.add_parser("status", help="is a free window open right now?")
    f.add_argument("campaign", nargs="?", default="campaigns/glass-valley-free.json")
    f.add_argument("--db")
    f.set_defaults(func=cmd_free_status)

    f = fs.add_parser("claim", help="claim one free order (opens a browser)")
    f.add_argument("--service", required=True, choices=sorted(free_api.KEY_TO_ID))
    f.add_argument("--link", required=True)
    f.add_argument("--headful", action="store_true")
    f.add_argument("--force", action="store_true", help="claim even if the panel says locked")
    f.add_argument("--dry-run", action="store_true")
    f.add_argument("--db")
    f.set_defaults(func=cmd_free_claim)

    f = fs.add_parser("probe", help="can this machine mint an anti-bot token? (no order)")
    f.add_argument("--service", default="likes", choices=sorted(free_api.KEY_TO_ID))
    f.add_argument("--headful", action="store_true")
    f.add_argument("--profile", default="./data/chrome-profile")
    f.set_defaults(func=cmd_free_probe)

    f = fs.add_parser("watch", help="claim every free window as it opens")
    f.add_argument("campaign", nargs="?", default="campaigns/glass-valley-free.json")
    f.add_argument("--interval", type=int, default=900)
    f.add_argument("--headful", action="store_true")
    f.add_argument("--db")
    f.set_defaults(func=cmd_free_watch)

    s = sub.add_parser("serve", help="control panel + engine (the web UI)")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--db")
    s.add_argument("--poll", type=int, help="seconds between checks")
    s.add_argument("--headful", action="store_true")
    s.add_argument("--no-engine", action="store_true", help="serve the UI only")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("targets", help="manage free-tier targets")
    ts = s.add_subparsers(dest="targets_cmd", required=True)
    t = ts.add_parser("add", help="add a link (YouTube channel -> auto-discover)")
    t.add_argument("link")
    t.add_argument("--pin", action="store_true")
    t.add_argument("--limit", type=int, default=20)
    t.add_argument("--no-discover", action="store_true")
    t.set_defaults(func=cmd_targets)
    t = ts.add_parser("discover", help="add every public upload of a YouTube channel")
    t.add_argument("link")
    t.add_argument("--limit", type=int, default=20)
    t.set_defaults(func=cmd_targets)
    t = ts.add_parser("rm", help="remove a target")
    t.add_argument("id", type=int)
    t.set_defaults(func=cmd_targets)
    t = ts.add_parser("pin", help="pin / unpin a target")
    t.add_argument("id", type=int)
    t.add_argument("--off", action="store_true")
    t.set_defaults(func=cmd_targets)
    t = ts.add_parser("list", help="list targets")
    t.set_defaults(func=cmd_targets)
    s.add_argument("--db")
    s.set_defaults(func=cmd_targets)

    s = sub.add_parser("engine", help="run the free-tier loop headless")
    s.add_argument("--once", action="store_true")
    s.add_argument("--poll", type=int)
    s.add_argument("--max-claims", type=int)
    s.add_argument("--profile", default="./data/chrome-profile")
    s.add_argument("--headful", action="store_true")
    s.add_argument("--db")
    s.set_defaults(func=cmd_engine)

    s = sub.add_parser("preflight", help="check a campaign against the live channel")
    s.add_argument("campaign", nargs="?", default="campaign.json")
    s.set_defaults(func=cmd_preflight)

    s = sub.add_parser("doctor", help="check key + panel reachability")
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("balance", help="panel balance")
    s.set_defaults(func=cmd_balance)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130
    except ZefameError as exc:
        print(f"zefame error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
