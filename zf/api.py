"""Zefame SMM panel API v2 client.

stdlib only (urllib) so it runs on a 512 MB Render free-tier worker with no
pip install step and no native deps.

Panel reference (https://zefame.com/bp/api):
    POST https://zefame.com/api/v2
    actions: services | add | status | refill | refill_status | cancel | balance
"""

from __future__ import annotations

import json
import logging
import random
import time
import urllib.error
import urllib.parse
import urllib.request

API_URL = "https://zefame.com/api/v2"

RETRY_STATUS = {429, 500, 502, 503, 504}


class ZefameError(RuntimeError):
    """Panel returned an error payload or an unusable response."""

    def __init__(self, message, payload=None, http_status=None):
        super().__init__(message)
        self.payload = payload or {}
        self.http_status = http_status

    @property
    def fatal(self):
        """True when retrying will not help."""
        msg = str(self).lower()
        return any(
            k in msg
            for k in (
                "incorrect service id",
                "incorrect order id",
                "not enough funds",
                "no funds",
                "invalid api key",
                "unauthorized",
                "forbidden",
                "insufficient balance",
            )
        )


class ZefameClient:
    """Thin, polite, retrying client for the zefame order API."""

    def __init__(
        self,
        key,
        base_url=API_URL,
        timeout=30,
        max_retries=4,
        min_interval=0.35,
        backoff_base=1.5,
        logger=None,
    ):
        if not key:
            raise ZefameError("ZEFAME_API_KEY is empty")
        self.key = key
        self.base_url = base_url
        self.timeout = timeout
        self.max_retries = max_retries
        self.min_interval = min_interval
        self.backoff_base = backoff_base
        self.log = logger or logging.getLogger("zf.api")
        self._last_call = 0.0
        self.calls = 0

    # ------------------------------------------------------------------ core
    def _throttle(self):
        gap = time.time() - self._last_call
        if gap < self.min_interval:
            time.sleep(self.min_interval - gap)
        self._last_call = time.time()

    def call(self, **params):
        """POST form-encoded params, return decoded JSON."""
        payload = dict(params)
        payload["key"] = self.key
        data = urllib.parse.urlencode(payload).encode()
        last_err = None

        for attempt in range(self.max_retries + 1):
            self._throttle()
            self.calls += 1
            req = urllib.request.Request(
                self.base_url,
                data=data,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                    "User-Agent": "zf-bomb/1.0 (+https://zefame.com)",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read().decode("utf-8", "replace")
                return self._parse(raw)
            except urllib.error.HTTPError as exc:  # noqa: PERF203
                body = exc.read().decode("utf-8", "replace")
                if exc.code in RETRY_STATUS and attempt < self.max_retries:
                    delay = min(self.backoff_base ** (attempt + 1) * 2, 45)
                    delay += random.uniform(0, 1.5)
                    self.log.warning(
                        "zefame HTTP %s, retry %s/%s in %.1fs",
                        exc.code, attempt + 1, self.max_retries, delay,
                    )
                    last_err = ZefameError(f"HTTP {exc.code}: {body[:200]}", {"raw": body}, exc.code)
                    time.sleep(delay)
                    continue
                raise ZefameError(f"HTTP {exc.code}: {body[:200]}", {"raw": body}, exc.code) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < self.max_retries:
                    delay = min(self.backoff_base ** (attempt + 1) * 2, 45)
                    delay += random.uniform(0, 1.5)
                    self.log.warning(
                        "zefame network error (%s), retry %s/%s in %.1fs",
                        exc, attempt + 1, self.max_retries, delay,
                    )
                    last_err = exc
                    time.sleep(delay)
                    continue
                raise ZefameError(f"network failure: {exc}") from exc

        raise ZefameError(f"zefame call failed after retries: {last_err}")

    @staticmethod
    def _parse(raw):
        text = raw.strip()
        if not text:
            raise ZefameError("empty response from panel")
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            # some panels answer html/plain text on errors
            raise ZefameError(f"non-JSON response: {text[:200]}", {"raw": text})
        if isinstance(data, dict):
            for err_key in ("error", "message"):
                if err_key in data and data[err_key]:
                    raise ZefameError(str(data[err_key]), data)
        return data

    # --------------------------------------------------------------- actions
    def services(self):
        """Full service catalog (list of dicts)."""
        data = self.call(action="services")
        if isinstance(data, dict):
            data = data.get("services", data.get("data", []))
        return data or []

    def add_order(
        self,
        service,
        link,
        quantity,
        runs=None,
        interval=None,
        comments=None,
        username=None,
    ):
        """Create an order. Returns the panel order id (int)."""
        params = {
            "action": "add",
            "service": int(service),
            "link": link,
            "quantity": int(quantity),
        }
        if runs:
            params["runs"] = int(runs)
        if interval:
            params["interval"] = int(interval)
        if comments:
            params["comments"] = comments
        if username:
            params["username"] = username
        data = self.call(**params)
        order_id = data.get("order") if isinstance(data, dict) else None
        if order_id is None:
            raise ZefameError(f"add order returned no id: {data}", data)
        return int(order_id)

    def order_status(self, order_id):
        data = self.call(action="status", order=int(order_id))
        return data if isinstance(data, dict) else {}

    def orders_status(self, order_ids):
        """Batch status for up to 100 ids. Returns {id: status_dict}."""
        ids = [int(i) for i in order_ids]
        if not ids:
            return {}
        data = self.call(action="status", orders=",".join(str(i) for i in ids))
        out = {}
        if isinstance(data, dict):
            for k, v in data.items():
                try:
                    out[int(k)] = v
                except (TypeError, ValueError):
                    continue
        elif isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and "order" in item:
                    out[int(item["order"])] = item
        return out

    def refill(self, order_id):
        """Create a refill for an order. Returns refill id (int) or None."""
        data = self.call(action="refill", order=int(order_id))
        if isinstance(data, dict):
            val = data.get("refill", data.get("error"))
        else:
            val = data
        if val is None or (isinstance(val, str) and val.lower().startswith("error")):
            return None
        try:
            return int(val)
        except (TypeError, ValueError):
            return None

    def refill_status(self, refill_id):
        data = self.call(action="refill_status", refill=int(refill_id))
        if isinstance(data, dict):
            return data.get("status", data)
        return data

    def cancel(self, order_id):
        data = self.call(action="cancel", orders=int(order_id))
        if isinstance(data, list) and data:
            first = data[0]
            if isinstance(first, dict):
                return bool(first.get("cancel"))
        if isinstance(data, dict):
            return bool(data.get("cancel"))
        return False

    def balance(self):
        data = self.call(action="balance")
        if isinstance(data, dict):
            return {
                "balance": float(data.get("balance", 0) or 0),
                "currency": data.get("currency", "USD"),
            }
        return {"balance": 0.0, "currency": "USD"}


class FakeClient:
    """Offline stand-in used by --dry-run and the test-suite.

    Records every call so a dry run shows exactly what would be sent.
    """

    def __init__(self, balance=1000.0, currency="EUR", logger=None):
        self.log = logger or logging.getLogger("zf.fake")
        self.calls = []
        self._order_seq = 90000
        self._balance = balance
        self.currency = currency
        self._catalog = None

    def _record(self, name, **kw):
        self.calls.append({"fn": name, **kw})

    def services(self):
        self._record("services")
        if self._catalog is None:
            from . import catalog as cat

            self._catalog = cat.bundled_catalog()
        return self._catalog

    def add_order(self, service, link, quantity, runs=None, interval=None, comments=None, username=None):
        self._record(
            "add_order",
            service=service,
            link=link,
            quantity=quantity,
            runs=runs,
            interval=interval,
            comments=comments,
            username=username,
        )
        self._order_seq += 1
        return self._order_seq

    def order_status(self, order_id):
        self._record("order_status", order_id=order_id)
        return {"charge": "1.23", "start_count": "1000", "status": "In progress", "remains": "400"}

    def orders_status(self, order_ids):
        self._record("orders_status", order_ids=list(order_ids))
        return {
            int(i): {"charge": "1.23", "start_count": "1000", "status": "In progress", "remains": "400"}
            for i in order_ids
        }

    def refill(self, order_id):
        self._record("refill", order_id=order_id)
        return 70000 + int(order_id)

    def refill_status(self, refill_id):
        self._record("refill_status", refill_id=refill_id)
        return {"status": "Completed"}

    def cancel(self, order_id):
        self._record("cancel", order_id=order_id)
        return True

    def balance(self):
        self._record("balance")
        return {"balance": self._balance, "currency": self.currency}
