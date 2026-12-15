"""Minimal Kalshi Trade API v2 client (public market data + signed portfolio calls)."""
import base64
import time
import uuid
from urllib.parse import urlparse

import requests


def dollars(obj: dict, key: str) -> float | None:
    """Read a price as dollars, accepting both new '<key>_dollars' strings and legacy cents ints."""
    v = obj.get(f"{key}_dollars")
    if v not in (None, ""):
        return float(v)
    v = obj.get(key)
    if v not in (None, ""):
        return float(v) / 100.0
    return None


def qty(obj: dict, key: str) -> float:
    """Read a count, accepting both '<key>_fp' strings and legacy ints."""
    v = obj.get(f"{key}_fp")
    if v not in (None, ""):
        return float(v)
    v = obj.get(key)
    return float(v) if v not in (None, "") else 0.0


class KalshiClient:
    def __init__(self, base_url: str, key_id: str = "", private_key_pem: str = "", timeout: int = 20):
        self.base_url = base_url.rstrip("/")
        self.key_id = key_id
        self.timeout = timeout
        self.session = requests.Session()
        self._key = None
        if private_key_pem:
            from cryptography.hazmat.primitives import serialization
            self._key = serialization.load_pem_private_key(private_key_pem.encode(), password=None)

    @property
    def authenticated(self) -> bool:
        return bool(self._key and self.key_id)

    # --- auth ---
    def _headers(self, method: str, path: str) -> dict:
        if not self.authenticated:
            return {}
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        ts = str(int(time.time() * 1000))
        full_path = urlparse(self.base_url + path).path  # signed path excludes the query string
        msg = (ts + method.upper() + full_path).encode()
        sig = self._key.sign(
            msg,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
            hashes.SHA256(),
        )
        return {
            "KALSHI-ACCESS-KEY": self.key_id,
            "KALSHI-ACCESS-TIMESTAMP": ts,
            "KALSHI-ACCESS-SIGNATURE": base64.b64encode(sig).decode(),
        }

    def _req(self, method: str, path: str, params=None, json=None, auth=False):
        headers = self._headers(method, path) if auth else {}
        for attempt in range(4):
            r = self.session.request(method, self.base_url + path, params=params, json=json,
                                     headers=headers, timeout=self.timeout)
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(1.5 * (attempt + 1))
                if auth:
                    headers = self._headers(method, path)
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"Kalshi {method} {path} -> {r.status_code}: {r.text[:300]}")
            return r.json() if r.content else {}
        raise RuntimeError(f"Kalshi {method} {path} failed after retries ({r.status_code})")

    # --- public ---
    def markets(self, **params) -> list[dict]:
        out, cursor = [], None
        while True:
            p = dict(params, limit=200)
            if cursor:
                p["cursor"] = cursor
            d = self._req("GET", "/markets", params=p)
            out.extend(d.get("markets", []))
            cursor = d.get("cursor")
            if not cursor or not d.get("markets"):
                return out

    def market(self, ticker: str) -> dict:
        return self._req("GET", f"/markets/{ticker}").get("market", {})

    # --- portfolio (signed) ---
    def balance(self) -> float:
        d = self._req("GET", "/portfolio/balance", auth=True)
        return dollars(d, "balance") or 0.0

    def positions(self) -> list[dict]:
        out, cursor = [], None
        while True:
            p = {"limit": 200, **({"cursor": cursor} if cursor else {})}
            d = self._req("GET", "/portfolio/positions", params=p, auth=True)
            out.extend(d.get("market_positions", []))
            cursor = d.get("cursor")
            if not cursor or not d.get("market_positions"):
                return out

    def fills(self, min_ts: int) -> list[dict]:
        out, cursor = [], None
        while True:
            p = {"limit": 200, "min_ts": min_ts, **({"cursor": cursor} if cursor else {})}
            d = self._req("GET", "/portfolio/fills", params=p, auth=True)
            out.extend(d.get("fills", []))
            cursor = d.get("cursor")
            if not cursor or not d.get("fills"):
                return out

    def resting_orders(self) -> list[dict]:
        return self._req("GET", "/portfolio/orders", params={"status": "resting", "limit": 200},
                         auth=True).get("orders", [])

    def cancel_order(self, order_id: str) -> dict:
        return self._req("DELETE", f"/portfolio/orders/{order_id}", auth=True)

    def buy_limit(self, ticker: str, side: str, count: int, price: float) -> dict:
        """Buy `count` contracts of `side` ('yes'/'no') at limit `price` dollars."""
        cents = int(round(price * 100))
        body = {
            "ticker": ticker,
            "action": "buy",
            "side": side,
            "count": int(count),
            "type": "limit",
            f"{side}_price": cents,
            "client_order_id": str(uuid.uuid4()),
        }
        return self._req("POST", "/portfolio/orders", json=body, auth=True).get("order", {})
