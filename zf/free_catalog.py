"""The complete free-service catalogue of zefame, per platform.

22 services across 6 platforms, each with its own quantity, window and the
kind of link it wants.  The parameter names below are the ones their own
pages use - `check` and `order` do NOT use the same key on every platform
(YouTube sends `videoId`, Instagram `postId`, Twitter `tweetId`, Facebook and
Telegram `username`, and Telegram views sends no id at all), and the server
scopes the free window per (service, target).

kind -> what the target link is:
    video    a single video / post / tweet (the window is per link)
    reel     an instagram reel
    post     a post (instagram p/, facebook post, telegram message)
    profile  a channel / profile / page (the window is per account)
    channel  a telegram channel
    tweet    a single tweet
"""

from __future__ import annotations

import re

# ---------------------------------------------------------------- catalogue
SERVICES = [
    # id, platform, key, label, qty, window seconds, badge, kind, id_param, id_kind
    dict(id=229, platform="tiktok", key="views", label="TikTok views", qty=100,
         timer_s=1800, badge="Illimité", kind="video", id_param="videoId", id_kind="raw"),
    dict(id=228, platform="tiktok", key="followers", label="TikTok followers", qty=10,
         timer_s=86400, badge="Illimité", kind="profile", id_param="username", id_kind="tiktok_user"),
    dict(id=232, platform="tiktok", key="likes", label="TikTok likes", qty=10,
         timer_s=10800, badge="Illimité", kind="video", id_param="videoId", id_kind="raw"),
    dict(id=235, platform="tiktok", key="shares", label="TikTok shares", qty=10,
         timer_s=3600, badge="Illimité", kind="video", id_param="videoId", id_kind="raw"),
    dict(id=236, platform="tiktok", key="saves", label="TikTok saves", qty=30,
         timer_s=1200, badge="Limité", kind="video", id_param="videoId", id_kind="raw"),

    dict(id=234, platform="instagram", key="likes", label="Instagram likes", qty=10,
         timer_s=1800, badge="Illimité", kind="post", id_param="postId", id_kind="ig_post",
         kinds=("post", "reel")),
    dict(id=237, platform="instagram", key="views", label="Instagram reel views", qty=300,
         timer_s=300, badge="Limité", kind="reel", id_param="postId", id_kind="ig_post"),
    dict(id=233, platform="instagram", key="followers", label="Instagram followers", qty=10,
         timer_s=86400, badge="Illimité", kind="profile", id_param="username", id_kind="ig_user"),
    dict(id=238, platform="instagram", key="story_views", label="Instagram story views", qty=100,
         timer_s=86400, badge="Illimité", kind="profile", id_param="username", id_kind="ig_user"),

    dict(id=231, platform="twitter", key="views", label="Tweet views", qty=100,
         timer_s=1200, badge="Illimité", kind="tweet", id_param="tweetId", id_kind="tw_tweet"),
    dict(id=239, platform="twitter", key="followers", label="Twitter followers", qty=10,
         timer_s=172800, badge="Illimité", kind="profile", id_param="username", id_kind="tw_user",
         check_link=True),
    dict(id=240, platform="twitter", key="likes", label="Tweet likes", qty=10,
         timer_s=86400, badge="Illimité", kind="tweet", id_param="tweetId", id_kind="tw_tweet"),
    dict(id=241, platform="twitter", key="retweets", label="Tweet retweets", qty=10,
         timer_s=86400, badge="Illimité", kind="tweet", id_param="tweetId", id_kind="tw_tweet"),

    dict(id=242, platform="facebook", key="post_likes", label="Facebook post likes", qty=10,
         timer_s=10800, badge="Illimité", kind="post", id_param="username", id_kind="fb_post"),
    dict(id=243, platform="facebook", key="views", label="Facebook video views", qty=100,
         timer_s=43200, badge="Illimité", kind="video", id_param="username", id_kind="fb_post"),
    dict(id=244, platform="facebook", key="followers", label="Facebook followers", qty=10,
         timer_s=43200, badge="Illimité", kind="profile", id_param="username", id_kind="fb_user"),

    dict(id=245, platform="youtube", key="views", label="YouTube views", qty=100,
         timer_s=172800, badge="Illimité", kind="video", id_param="videoId", id_kind="yt_video"),
    dict(id=246, platform="youtube", key="likes", label="YouTube likes", qty=10,
         timer_s=7200, badge="Illimité", kind="video", id_param="videoId", id_kind="yt_video"),
    dict(id=247, platform="youtube", key="subscribers", label="YouTube subscribers", qty=100,
         timer_s=86400, badge="Illimité", kind="profile", id_param="videoId", id_kind="yt_channel"),

    dict(id=248, platform="telegram", key="views", label="Telegram post views", qty=20,
         timer_s=10800, badge="Illimité", kind="post", id_param=None, id_kind=None),
    dict(id=249, platform="telegram", key="members", label="Telegram channel members", qty=30,
         timer_s=86400, badge="Illimité", kind="channel", id_param="username", id_kind="tg_channel",
         check_link=True),
]

PAGES = {
    229: "/free-tiktok-views", 228: "/free-tiktok-followers", 232: "/free-tiktok-likes",
    235: "/free-tiktok-shares", 236: "/free-tiktok-saves", 234: "/free-instagram-likes",
    237: "/free-instagram-views", 233: "/free-instagram-followers",
    238: "/free-instagram-story-views", 231: "/free-twitter-views",
    239: "/free-twitter-followers", 240: "/free-twitter-likes", 241: "/free-twitter-retweets",
    242: "/free-facebook-post-likes", 243: "/free-facebook-views",
    244: "/free-facebook-followers", 245: "/free-youtube-views", 246: "/free-youtube-likes",
    247: "/free-youtube-subscribers", 248: "/free-telegram-views",
    249: "/free-telegram-channel-members",
}

for _svc in SERVICES:
    _svc["page"] = PAGES.get(_svc["id"], "")

BY_ID = {s["id"]: s for s in SERVICES}
BY_KEY = {f"{s['platform']}:{s['key']}": s for s in SERVICES}

PLATFORMS = ["youtube", "tiktok", "instagram", "twitter", "facebook", "telegram"]

# the input id their pages use for the link field
LINK_INPUT = {
    "youtube": "youtube-link",
    "tiktok": "tiktok-link",
    "instagram": "instagram-link",
    "twitter": "twitter-link",
    "facebook": "facebook-link",
    "telegram": "telegram-link",
}


# --------------------------------------------------------------- extractors
def extract_raw(link):
    """TikTok videos: the server resolves the link itself."""
    return link


def extract_tiktok_user(link):
    m = re.search(r"tiktok\.com/@?([a-zA-Z0-9._]+)", link)
    return m.group(1) if m else None


def extract_ig_post(link):
    m = re.search(r"instagram\.com/(?:p|reel|tv)/([A-Za-z0-9_-]+)", link)
    return m.group(1) if m else None


def extract_ig_user(link):
    m = re.search(r"instagram\.com/([\w.]+)", link)
    if not m:
        return None
    handle = m.group(1)
    return None if handle in ("p", "reel", "tv", "stories", "explore") else handle


def extract_tw_tweet(link):
    m = re.search(r"(?:twitter\.com|x\.com)/[^/]+/status/(\d+)", link)
    return m.group(1) if m else None


def extract_tw_user(link):
    m = re.search(r"(?:twitter\.com|x\.com)/(?:@)?([A-Za-z0-9_]{1,15})(?:[/?#]|$)", link)
    return m.group(1) if m else None


def extract_fb_post(link):
    for pat in (r"/share/(?:[prv]/)?([a-zA-Z0-9_-]+)", r"/posts/([0-9]+)",
                r"facebook\.com/[^/]+/videos/([0-9]+)", r"/permalink\.php\?story_fbid=([0-9]+)"):
        m = re.search(pat, link)
        if m:
            return m.group(1)
    return None


def extract_fb_user(link):
    m = re.search(r"profile\.php\?id=(\d+)", link)
    if m:
        return m.group(1)
    m = re.search(r"facebook\.com/(?:pages/[^/]+/)?([A-Za-z0-9.\-]+)(?:[/?#]|$)", link)
    return m.group(1) if m else None


def extract_yt_video(link):
    for pat in (r"[?&]v=([\w-]{11})", r"youtu\.be/([\w-]{11})",
                r"youtube\.com/(?:embed|shorts|live)/([\w-]{11})"):
        m = re.search(pat, link)
        if m:
            return m.group(1)
    return None


def extract_yt_channel(link):
    for pat in (r"youtube\.com/@[a-zA-Z0-9._-]+", r"youtube\.com/channel/[\w-]+",
                r"youtube\.com/c/[a-zA-Z0-9._-]+", r"youtube\.com/user/[a-zA-Z0-9._-]+"):
        m = re.search(pat, link)
        if m:
            return m.group(0)
    return None


def extract_tg_channel(link):
    m = re.search(r"(?:t\.me|telegram\.me|telegram\.dog)/(?:s/)?@?([A-Za-z][A-Za-z0-9_]{3,31})"
                  r"(?:[/?#]|$)", link)
    if m:
        return m.group(1)
    m = re.search(r"(?:t\.me|telegram\.me|telegram\.dog)/(?:joinchat/|\+)([A-Za-z0-9_-]{5,})", link)
    return m.group(1) if m else None


EXTRACTORS = {
    "raw": extract_raw,
    "tiktok_user": extract_tiktok_user,
    "ig_post": extract_ig_post,
    "ig_user": extract_ig_user,
    "tw_tweet": extract_tw_tweet,
    "tw_user": extract_tw_user,
    "fb_post": extract_fb_post,
    "fb_user": extract_fb_user,
    "yt_video": extract_yt_video,
    "yt_channel": extract_yt_channel,
    "tg_channel": extract_tg_channel,
}


def target_id(service, link):
    """The id the panel expects for this service, or None."""
    kind = service.get("id_kind")
    if not kind:
        return None
    value = EXTRACTORS[kind](link or "")
    return value


# ------------------------------------------------------------- link routing
def classify(link):
    """(platform, kind) for a pasted link, or (None, None).

    kind is one of: video, reel, post, profile, channel, tweet
    """
    link = (link or "").strip()
    low = link.lower()
    if "youtube.com" in low or "youtu.be" in low:
        if re.search(r"youtu\.be/[\w-]{11}", link) or re.search(r"[?&]v=[\w-]{11}", link) \
                or "/shorts/" in low or "/live/" in low or "/embed/" in low:
            return "youtube", "video"
        if re.search(r"youtube\.com/(?:@|channel/|c/|user/)", link):
            return "youtube", "profile"
        return "youtube", "profile"
    if "tiktok.com" in low or "tt.site" in low:
        if "/video/" in low or "/photo/" in low or "vm.tiktok" in low or "vt.tiktok" in low:
            return "tiktok", "video"
        return "tiktok", "profile"
    if "instagram.com" in low:
        if "/reel/" in low:
            return "instagram", "reel"
        if "/p/" in low or "/tv/" in low:
            return "instagram", "post"
        return "instagram", "profile"
    if "twitter.com" in low or "x.com" in low:
        if "/status/" in low:
            return "twitter", "tweet"
        return "twitter", "profile"
    if "facebook.com" in low or "fb.com" in low:
        if "/videos/" in low or "/share/v/" in low:
            return "facebook", "video"
        if "/posts/" in low or "/share/" in low or "permalink" in low:
            return "facebook", "post"
        return "facebook", "profile"
    if "t.me" in low or "telegram.me" in low or "telegram.dog" in low:
        if re.search(r"t\.me/[^/]+/\d+", link) or re.search(r"telegram\.me/[^/]+/\d+", link):
            return "telegram", "post"
        return "telegram", "channel"
    return None, None


def services_for(platform, kind):
    """Which free services can use a target of this platform/kind."""
    out = []
    for svc in SERVICES:
        if svc["platform"] != platform:
            continue
        kinds = svc.get("kinds") or (svc["kind"],)
        if kind in kinds:
            out.append(svc)
    return out


def describe(service):
    hours = service["timer_s"] / 3600.0
    window = (f"{int(hours)}h" if hours >= 1 else f"{service['timer_s'] // 60}min")
    return {
        "id": service["id"],
        "platform": service["platform"],
        "key": service["key"],
        "label": service["label"],
        "quantity": service["qty"],
        "timer_s": service["timer_s"],
        "timer": window,
        "badge": service["badge"],
        "kind": service["kind"],
        "id_param": service.get("id_param"),
    }
