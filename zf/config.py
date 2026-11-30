"""Configuration: env vars + campaign file."""

from __future__ import annotations

import json
import os

from . import catalog as cat

ENV_KEY = "ZEFAME_API_KEY"
ENV_DB = "ZF_DB"
ENV_CAMPAIGN = "ZF_CAMPAIGN"
ENV_CAMPAIGN_JSON = "ZF_CAMPAIGN_JSON"
ENV_BUDGET = "ZF_BUDGET_EUR"
ENV_PACE = "ZF_PACE"
ENV_INTERVAL = "ZF_INTERVAL_SEC"
ENV_HOLD = "ZF_HOLD"


def api_key():
    key = os.environ.get(ENV_KEY, "").strip()
    if not key:
        for path in (".env", "/etc/zf/.env"):
            key = _key_from_env_file(path)
            if key:
                break
    return key


def _key_from_env_file(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                name, _, value = line.partition("=")
                if name.strip() == ENV_KEY:
                    return value.strip().strip('"').strip("'")
    except OSError:
        return ""
    return ""


def load_spec(path=None):
    """Load a campaign spec from a file path, an inline JSON env var, or a default."""
    path = path or os.environ.get(ENV_CAMPAIGN) or "campaign.json"
    if os.environ.get(ENV_CAMPAIGN_JSON) and path == "campaign.json":
        return json.loads(os.environ[ENV_CAMPAIGN_JSON])
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def settings(spec=None, overrides=None):
    """Merge env + spec + CLI overrides into one settings dict."""
    spec = spec or {}
    cfg = {
        "budget_eur": _float(os.environ.get(ENV_BUDGET), None),
        "pace": os.environ.get(ENV_PACE) or spec.get("pace") or "balanced",
        "interval_sec": _int(os.environ.get(ENV_INTERVAL), 600),
        "hold": _bool(os.environ.get(ENV_HOLD), True),
        "db": os.environ.get(ENV_DB) or "./data/zefame.db",
    }
    if spec.get("budget_eur") is not None:
        cfg["budget_eur"] = _float(spec.get("budget_eur"), cfg["budget_eur"])
    if spec.get("pace"):
        cfg["pace"] = spec.get("pace")
    if spec.get("hold") is not None:
        cfg["hold"] = bool(spec["hold"])
    if overrides:
        cfg.update({k: v for k, v in overrides.items() if v is not None})
    return cfg


def resolve_catalog(client=None, use_live=True):
    """Live catalog: the panel's own `services` (needs a key) + the keyless
    live catalogue, intersected with the offline snapshot.

    Nothing here needs an API key - the keyless catalogue alone is enough for
    live prices.  With a key we additionally get the panel's own numbers.
    """
    import logging

    snapshot = cat.bundled_catalog()
    if not use_live:
        return snapshot

    panel = None
    if client is not None:
        try:
            panel = cat.live_catalog(client)
        except Exception as exc:  # noqa: BLE001
            logging.getLogger("zf").warning("panel catalog unavailable (%s)", exc)
    store = None
    try:
        store = cat.store_catalog()
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("zf").warning("store catalog unavailable (%s)", exc)

    if panel is None and store is None:
        return snapshot
    return cat.merge_sources(snapshot, store=store, panel=panel)


def _float(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _bool(value, default):
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")
