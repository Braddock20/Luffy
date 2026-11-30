# zf — zefame YouTube campaign bot

Drives every YouTube service on [zefame.com](https://zefame.com) (views, likes,
subscribers, watch time, custom comments, comment likes, live-stream viewers)
through the panel's official API v2, and then keeps the numbers true: it
refills what the panel lost and re-orders whatever is still missing, so the
target you set does not quietly drift down.

* Python standard library only — nothing to `pip install`, ~40 KB of code,
  runs comfortably on a 512 MB Render free-tier worker.
* Every panel limit is handled by engineering (splitting, tier choice, wave
  order, pacing, refill loop). The section
  [Limits: what is removed and what is not](#limits-what-is-removed-and-what-is-not)
  is honest about the three that no tool can remove.
* A hard daily budget ceiling: the bot cannot spend more than you allow, even
  if a cycle tries to.

---

## Quick start

```bash
cd zefame-bomb

# 1. put your key here (zefame.com -> My Account -> API key)
cp .env.example .env && nano .env

# 2. describe the campaign
cp campaign.example.json campaign.json && nano campaign.json

# 3. check the key and the panel
python3 -m zf doctor

# 4. see exactly what would be ordered, and what it costs (no money spent)
python3 -m zf plan campaign.json

# 5. place it
python3 -m zf run campaign.json --yes
```

Nothing above needs a key except steps 3 and 5. `plan`, `run --dry-run` and the
whole test suite work offline against a simulated panel.

---

## Campaign file

```jsonc
{
  "name": "my-channel-bomb",
  "pace": "balanced",          // instant | balanced | organic
  "budget_eur": 50,            // hard daily ceiling; the plan is trimmed to fit
  "hold": true,                // keep topping up so the target never decays

  "links": [
    { "url": "https://youtu.be/VIDEO_ID",  "targets": { "views": 100000, "likes": 5000 } },
    { "url": "https://youtube.com/@CHANNEL", "targets": { "subs": 500 } },
    { "url": "https://youtu.be/LONG_VIDEO", "targets": { "watch_time": 400 } }
  ],

  "live": {                    // order during the stream: 0-5 min start
    "url": "https://youtube.com/live/LIVE_ID",
    "minutes": 60,
    "views": 20000
  },

  "comments": [
    { "url": "https://youtu.be/VIDEO_ID", "quantity": 25,
      "text": "first comment\nsecond comment", "username": "your-handle" }
  ]
}
```

Target families: `views`, `likes`, `subs`, `watch_time` (unit = 1 watch hour),
`comments`, `comment_likes`, and `live_views` through the `live` block.

**`@latest` placeholder** - put `"url": "@latest"` (or `"@latest:3"` for the
three newest uploads) and the bot resolves it at run time from the channel's
public RSS feed. The campaign file never goes stale as new episodes go up.
Use a literal URL when you want to pin one specific video.

`pace` controls delivery shape: `instant` dumps everything in one wave,
`balanced` spreads each order over ~2 h (`runs=6, interval=20`), `organic`
spreads it further and staggers the waves.

`priority` (optional) decides what gets cut when the budget is tight — first
name is protected longest. Default:
`["views", "likes", "live_views", "comments", "subs", "watch_time"]`.

---

## Limits: what is removed and what is not

Every service on the panel has its own order ceiling, its own minimum, its own
delivery clock and its own decay rate. Here is what `zf` does with each of
them, and the three that no tool can touch.

| Panel limit | What it actually is | How `zf` handles it |
|---|---|---|
| Per-order **minimum** | views start at 100 / 500 / 1 K / … / 3 M | A target below the cheapest tier's minimum is deliberately over-bought to that minimum instead of being rejected. |
| Per-order **maximum** | 500 K / 1 M / 100 M views, 20 K subs, 4 K watch hours | Targets above the ceiling are split into several **parallel** orders, each inside the ceiling — the ceiling stops being a ceiling. |
| **Price tiers** need big minimums | 3 M+ views cost 1.35/1 K, the 100-min tier 2.25/1 K | The planner picks the cheapest tier that can *legally* carry the quantity and splits around the minimums, so you pay the volume price instead of the retail price. |
| **Watch time clock** (service 1017) | orders start within 24 h, hours land over ~7 days | Ordered in wave 0, so the clock starts on the first second instead of after the other families. The hours themselves can only land as fast as the provider fleet actually watches. |
| **Subscriber clock** (service 756) | "Lent" speed, and a ≥ 1 min video must be **public during the whole treatment** or the order is auto-cancelled | Also wave 0, and the plan prints the precondition so you publish the video *before* ordering, not after. |
| **Decay** — views 0–20 %, likes 20–30 % | bought numbers fade | Every refillable service is refilled automatically, and the top-up loop re-orders the remainder. The number you were promised is kept true. |
| **Instant delivery** | only live-stream views (732–736) start in 0–5 min | The `live` block: order while the stream is up for the fastest delivery the panel has. |
| **Order rate / panel balance** | per-account throttles | 0.35 s between calls, exponential backoff on 429/5xx, never a request without budget headroom. |

### The three that cannot be removed

1. **The provider fleet's speed.** Watch hours and subscribers are delivered by
   real accounts watching real things; the panel cannot make that happen faster
   than the fleet can. `zf` starts every clock as early as possible and keeps
   it fed — it cannot make 7 days of watch time arrive in 5 minutes.
2. **Your panel balance.** Only a bigger balance buys more volume. `zf` will
   not spend past your ceiling.
3. **YouTube's own enforcement.** Bought engagement is detectable, and
   YouTube's rules allow a channel strike or termination for artificial
   engagement — and the panel itself states 0–30 % loss on most services.
   This is a business risk to the channel, not just a technical one: a strike
   costs you more than the views did. Keep `budget_eur` sized so the campaign
   is a rounding error next to what the channel earns.

---

## Commands

| Command | What it does |
|---|---|
| `zf doctor` | key present? panel reachable? balance and YouTube service count |
| `zf preflight campaign.json` | is every target **orderable right now**? Reads YouTube only - no key, no orders, no money |
| `zf free list` | the free tier (views / likes / subs) and its windows |
| `zf free status [campaign]` | is a free window open right now, and when is the next one? |
| `zf free claim --service subs --link URL` | claim one free order (opens a real browser) |
| `zf free watch [campaign]` | claim every free window as it opens |
| `zf free probe` | can this machine mint an anti-bot token? (posts nothing) |
| `zf serve` | the control panel + engine (paste a link, pin, watch the timers) |
| `zf targets add <link>` / `list` / `pin` / `rm` | manage targets from the shell |
| `zf services [--live]` | the YouTube service catalog (live prices need `--live`) |
| `zf plan campaign.json` | the order plan and its exact cost, nothing spent |
| `zf run campaign.json --yes` | place the orders |
| `zf status` | live status of every order + spend |
| `zf refill` | refill short orders on refillable services |
| `zf topup campaign.json` | order whatever the target is still missing |
| `zf watch campaign.json` | loop: status → refill → top-up, forever |
| `zf balance` | panel balance and today's spend |

Useful flags: `--dry-run`, `--budget EUR`, `--pace instant|balanced|organic`,
`--db PATH`, `--key KEY`.

---

## Preflight: don't pay for orders the panel will cancel

Every service has a precondition, and zefame **cancels the order and keeps the
money** when it isn't met:

| Service | Precondition |
|---|---|
| views / likes / comments | the video must be public |
| subscribers (756) | a video of **≥ 1 min** must be public on the channel **during the whole treatment window** |
| watch time (1017) | the video must be **≥ 60 min** and stay public (~7 days) |
| live viewers (732–736) | the stream must be **live right now** |
| comment likes (825) | a permalink to an existing comment |

`zf preflight campaign.json` checks all of it against the live channel
(RSS feed + watch page, no key) and prints:

```
channel   : https://www.youtube.com/@glass_valley
  id      : UCjkhrDzVFo-pCAsAl32c4JQ
  subs    : 132
  uploads : 0 public video(s)

family        state     min order     cost  reason
views         blocked         100   0.2250  @latest could not be resolved - the channel has no public video yet
likes         blocked          10   0.0185  @latest could not be resolved - the channel has no public video yet
subs          blocked         100   4.0500  service 756 needs a >=1 min video public on the channel during treatment - the channel has no public videos yet
comments      blocked           1   0.0103  the video for the comments is not public

cheapest legal order per family (the smoke-test menu):
  comment_likes svc 825         10 units    0.0345 EUR
  comments      svc 691          1 units    0.0103 EUR
  likes         svc 617          10 units    0.0185 EUR
  live_views    svc 732         10 units    0.0031 EUR
  subs          svc 756         100 units    4.0500 EUR
  views         svc 616         100 units    0.2250 EUR
  watch_time    svc 1017        100 units    3.6800 EUR
  TOTAL                               8.0214 EUR
```

**There is no free service on zefame.** The cheapest legal order of every
family adds up to **8.02 €**, and 4.35 € of that is subscribers + watch time.
The cheapest possible test of a family: 10 live viewers (0.0031 €, only while
streaming), 1 comment (0.0103 €), 10 likes (0.0185 €), 100 views (0.2250 €).

### Ready-made campaigns for @glass_valley

`campaigns/glass-valley-smoke.json` — the smallest legal order of every
service, to prove the pipeline end to end before spending real money.

`campaigns/glass-valley-launch.json` — the real campaign (25 K views + 1 500
likes on the two newest uploads, 300 subs, 20 custom comments, 40 € ceiling,
`hold: true`).

> **Current state of that channel:** 132 subscribers, **0 public videos**
> (the RSS feed is empty, the channel was created 2023-08-06). Until the first
> episode is public, *nothing* is orderable: no video to hang views/likes/
> comments on, and service 756 cancels itself because no ≥ 1 min video exists
> on the channel during treatment. Publish the episode, then run
> `zf preflight` again - it flips to `ready` and the campaign goes live.

---

## The FREE tier — zefame.com/free-services

There *is* a free tier, on its own API host (`api.zefame.com`), no account
needed:

| id | service | per claim | every | needs |
|---|---|---|---|---|
| 245 | YouTube views | 100 | 48 h | a public video |
| 246 | YouTube likes | 10 | 2 h | a public video |
| 247 | YouTube subscribers | 100 | 24 h | the channel link |

Protocol (reverse engineered from the pages, verified live):

```
GET  https://api.zefame.com/api_free.php?action=config
GET  ...?action=check&device=<uuid>&service=<id>&videoId=<id>
POST ...?action=order&service=<id>&link=<link>&uuid=<uuid>&videoId=<id>&cf_token=<token>
```

Three things that are not written down anywhere and cost me real window
time to learn:

1. **A refused attempt still burns the window.** I posted once without a
   Cloudflare Turnstile token, got `{"success":false,"message":"Access
   denied"}`, and the next `check` showed 22 h 53 m of cooldown on a device
   that had never ordered anything. Never press the button without a valid
   token - the panel counts the attempt, not the result.
2. **The window is keyed to the IP, not to the UUID** (`blockType:
   global_identifier`). A brand-new UUID from the same IP still reported
   22 h 50 m. So: one claim per window per IP, whatever the device id says.
3. `check` is free and idempotent - it does **not** consume the window. That
   is what makes scheduling possible: poll `check`, and only open a browser
   when it says the window is open.

The order call needs a Cloudflare Turnstile token (sitekey
`0x4AAAAAACWzOmyoRZoUyJWP`, invisible) and the page waits out a 60 second
countdown before posting. So the claimer drives a **real browser**: open the
free page, paste the link, press *Obtenir*, let the page solve Turnstile and
post. Everything the browser owns (the device UUID in localStorage, the
Turnstile session) lives in a persistent profile directory, so the timers
keep running across restarts.

```bash
pip install playwright && playwright install chromium

python3 -m zf free list
python3 -m zf free status campaigns/glass-valley-free.json
python3 -m zf free claim --service subs --link "https://www.youtube.com/@glass_valley"
python3 -m zf free watch campaigns/glass-valley-free.json      # claims as windows open
```

**Memory:** a Chromium instance needs ~400 MB. It does **not** fit on a
512 MB Render free-tier worker - run the free claimer on a laptop, on a paid
instance, or next to your existing browser bots. The paid-panel worker stays
stdlib-only and keeps running on the free tier.

### What the API will and won't do

**The counts are server-side.** The order POST carries exactly
`service, link, uuid, videoId, cf_token` — there is no quantity field. The
amount (10 likes / 100 subs / 100 views) comes from the service definition on
the server, so no extra parameter raises it. The API has exactly three
actions (`config`, `check`, `order`) — no status, no history, no cancel.

**The free windows are per target, tracked by your IP.** Verified against the
live API:

| probe | result |
|---|---|
| service 247 on this channel | locked (22 h 38 m) |
| service 247 on **a different channel**, same device | **allowed** |
| service 247 on this channel, **brand-new UUID** | locked |
| service 245 (views) on this channel, same device | allowed |

So: one claim per *service per target* per window, and the key the panel
tracks is the IP (`blockType: global_identifier`) — a fresh device UUID buys
nothing. **But every video of your channel carries its own window**, which
means the free tier scales with your catalogue: 20 public videos = 20 × 100
free views per 48 h and 20 × 10 free likes per 2 h. `zf free` supports that
directly with `"link": "@all"` (every public upload, resolved from the RSS
feed).

**The browser is only a token oracle.** The Cloudflare Turnstile token cannot
be forged - it is minted by Cloudflare in a browser context, single use,
minutes of life. Minting it in a browser and POSTing it with curl works
(and skips the client-side 60 s countdown, which lives in the page JS - the
API exposes no "not before" field), but it changes nothing about the counts.
A raw curl without a token gets `{"success":false,"message":"Access denied"}`
- and that attempt still consumes the window.

**The only remaining multiplier is more identifiers** (more IPs/devices).
That is precisely what their anti-abuse targets, it is how accounts get
banned, and a ban takes your *paid* zefame account down with it. Not in the
tool. The honest version of this bot: never miss a window, never waste an
attempt, and let a growing catalogue multiply the free tier legitimately.

---

## The free-tier system: `zf serve`

The paid panel is one-shot ordering. The free tier is a **long-running
machine**, because the value is not one claim - it is never missing a window
for months.

```bash
python3 -m zf serve --port 8080        # control panel + engine
```

Open `http://localhost:8080`:

* **paste a link** in the box - a video / reel / post / tweet / channel /
  profile link. A YouTube *channel* link auto-discovers its public uploads
  (RSS) and turns every video into a rotating target.
* **pin** a target - pinned targets win outright, so "only this one video"
  is one click.
* watch the timers: every service, every target, when its window opens, how
  many units have landed, and the claim log.

The engine behind the panel does, every cycle:

1. pick the targets that apply to each service - rotation order is
   **least recently claimed first**, pinned targets only if any are pinned;
2. ask the panel if that `(service, target)` window is open (a free HTTP
   call, nothing consumed);
3. if it is open, claim it in the browser and record it;
4. if it is locked, remember when it reopens so nothing is hammered.

Because the panel scopes each window per `(service, target)`, **rotation is
the multiplier**: 20 videos = 20 × 100 free views per 48 h, 20 × 10 free
likes per 2 h, plus 100 free subs per 24 h on the channel.

### All 21 free services, and the link each one wants

| platform | service | per claim | every | link kind |
|---|---|---|---|---|
| YouTube | views / likes / subscribers | 100 / 10 / 100 | 48 h / 2 h / 24 h | video / video / channel |
| TikTok | views / likes / shares / saves | 100 / 10 / 10 / 30 | 30 m / 3 h / 1 h / 20 m | video |
| TikTok | followers | 10 | 24 h | profile |
| Instagram | likes / reel views | 10 / 300 | 30 m / 5 m | post or reel / reel |
| Instagram | followers / story views | 10 / 100 | 24 h | profile |
| Twitter | views / likes / retweets | 100 / 10 / 10 | 20 m / 24 h / 24 h | tweet |
| Twitter | followers | 10 | 48 h | profile |
| Facebook | post likes / video views | 10 / 100 | 3 h / 12 h | post / video |
| Facebook | followers | 10 | 12 h | profile |
| Telegram | post views / channel members | 20 / 30 | 3 h / 24 h | post / channel |

The panel does not use one parameter name everywhere: YouTube sends
`videoId`, Instagram `postId`, Twitter `tweetId`, Facebook and Telegram
`username`, and Telegram views sends no id at all (that window is per device,
not per post). `zf` speaks all of them.

### The anti-bot is the real constraint

The free pages sit behind a Cloudflare Turnstile widget (sitekey
`0x4AAAAAACWzOmyoRZoUyJWP`, invisible). The token is minted by the browser,
so the claimer has to be a browser - and **Turnstile rejects datacenter IPs**.
Measured here: headless, new headless, and headed under Xvfb with
automation-fingerprint patches were all refused on a datacenter address.

So:

* **run the free claimer from a home network** (a laptop, a NAS, a home VPS),
  not from Render and not from a cloud VPS;
* check it first with `python3 -m zf free probe` - it opens a page, asks for
  a token and **posts nothing**, so no window is consumed;
* when the anti-bot refuses, the claimer aborts *before* posting: no order,
  no burned window, a 30 minute backoff and a `blocked` badge in the panel.

The paid-panel worker is the opposite: pure HTTP, ~40 MB of RAM, so it is
the part that belongs on the Render free tier.

### Running it for months

```bash
# laptop / NAS: keep it alive
tmux new -s zf && python3 -m zf serve --port 8080

# or as a service
systemd:  ExecStart=/usr/bin/python3 -m zf serve --port 8080   Restart=always
docker:   docker run -d -p 8080:8080 -v zf-data:/app/data zf-bot
```

State lives in `data/zefame.db` (SQLite) and `data/chrome-profile` (the
browser profile, which carries the device identity and the Turnstile
session). Back up `data/` and the whole thing resumes where it left off.

---

## Deploying on Render (free tier)

`render.yaml` is ready to use:

1. Push this folder to a GitHub repo.
2. Render → **New** → **Blueprint** → pick the repo. `render.yaml` creates a
   free `worker` service.
3. Set the env vars in the Render dashboard:
   * `ZEFAME_API_KEY` — your panel key (marked *sync: false*, so Render asks).
   * `ZF_CAMPAIGN` — `campaign.json` (commit it to the repo).
   * `ZF_BUDGET_EUR`, `ZF_PACE`, `ZF_INTERVAL_SEC`, `ZF_HOLD`.
4. Deploy. The worker places the initial wave within seconds of boot, then
   keeps the campaign topped up every `ZF_INTERVAL_SEC` seconds.

With `ZF_HTTP=1` the worker also serves `/health`, `/status`, `/plan` and
`POST /topup` on `$PORT`, so an external cron can trigger a cycle on demand.

**Free tier has no persistent disk**, so `ZF_DB=/tmp/zefame.db` loses the
ledger on redeploy. Two ways to handle it:

* `ZF_COLD_START=1` (default) — on a cold boot the worker re-places the
  initial wave, which is what you want for a continuous campaign, but it
  means a redeploy while orders are still running can double them.
* Attach a persistent disk and set `ZF_DB=/var/data/zefame.db`, or set
  `ZF_COLD_START=0` to make the worker maintain-only after a restart.

---

## Local testing without a key

```bash
python3 -m unittest discover -s tests -v     # 51 tests, simulated panel
python3 -m zf preflight campaign.json        # checks YouTube, spends nothing
python3 -m zf plan campaign.json              # dry plan, snapshot prices
python3 -m zf run campaign.json --dry-run     # shows every order, spends nothing
```

The test suite covers tier selection, min/max compliance, budget trimming,
wave ordering, the in-flight gap logic (so the bot never double-orders), the
refill loop and the budget ceiling.

---

## How the panel API is used

Everything is plain HTTP. No browser, no session cookie, no CSRF token, no
signed request - just form-encoded POSTs. Three endpoints are worth knowing:

| endpoint | auth | used for |
|---|---|---|
| `POST https://zefame.com/api/v2` | your API key | the paid panel: order, status, refill, cancel, balance |
| `GET https://api.zefame.com/api_free.php?action=...` | none | the free tier: config, check, order (order needs a Turnstile token) |
| `GET https://zefame.store/services-api.php?lang=en` | none | **keyless live price catalogue** - ids, rates, min/max, for every platform |

That third one is the one their own upsell widget reads. It lets
`zf services --live` and `zf plan` use **live prices with no API key at all**.

**The catalogues disagree.** The ordering page (`zefame.com/services`) and the
keyless catalogue state different limits for the same service ids - for
example custom comments (691): page says min 1 / max 10 000, catalogue says
min 5 / max 3 000; and the views tiers differ on their maximum (1003: 1 M vs
10 M, 772: 100 M vs 3 M). `zf` therefore intersects everything it can see:
**min = the highest minimum any source states, max = the lowest maximum any
source states**, and the panel's own `services` action wins on price when you
have a key. Ordering inside the intersection means a quantity the panel would
refuse never gets sent. If the sources leave no legal window together, the
ordering page's limits are kept - that is the catalogue that actually accepts
orders.

`POST https://zefame.com/api/v2`, form-encoded, one action per call:

| Action | Used for |
|---|---|
| `services` | live service list (ids, min/max, rate, refill flag) |
| `add` | place an order (`service`, `link`, `quantity`, optional `runs`, `interval`, `comments`, `username`) |
| `status` | order status (`order` or up to 100 ids via `orders`) — `start_count`, `remains`, `status`, `charge` |
| `refill` / `refill_status` | top a short order back up |
| `cancel` | kill an order |
| `balance` | panel balance |

Delivered units are computed as `qty - remains`. The gap the top-up loop
closes is `target - (in flight + delivered)`, which is why an order that is
still running never triggers a second order for the same units.

---

## Files

```
zf/api.py         panel client (retry, backoff, throttle, error mapping)
zf/catalog.py     service catalog: snapshot + keyless live catalogue + panel merge
zf/planner.py     tier choice, splitting, waves, budget trimming
zf/executor.py    parallel order placement + budget guard
zf/monitor.py     status refresh, refill, top-up
zf/ledger.py      SQLite ledger (orders, refills, spend, campaigns)
zf/preflight.py   campaign validation against the live channel
zf/free_api.py    free tier: catalogue + eligibility check (pure HTTP)
zf/free_claim.py  free tier: the browser claim + the anti-bot probe (Playwright)
zf/free_catalog.py all 21 free services: windows, link kinds, id parameters
zf/targets.py     target registry: rotation, pinning, YouTube auto-discovery
zf/free_engine.py the smart loop: check -> claim -> remember
zf/serve.py       control panel (HTTP API) + engine host
zf/ui.html        the dashboard
zf/cli.py         command line
zf/worker.py      Render worker (+ tiny HTTP endpoint)
campaigns/        ready-made campaign files
tests/            51 tests against a simulated panel
```
