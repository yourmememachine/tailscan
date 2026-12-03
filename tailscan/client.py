"""CoinGecko API client (stdlib only).

The Analyst key is read from the COINGECKO_API_KEY environment variable
and sent as the x-cg-pro-api-key header to the Pro API. It never leaves
the server: no payload returned to a browser contains it.

Without a key the client falls back to the public GeckoTerminal API —
the same CoinGecko onchain data family with the same payload shapes —
and says so in `source`, so the demo never silently pretends to be
something it is not.

Responses are cached in memory with per-endpoint TTLs, and calls are
spaced to respect rate limits: a screener page fans out, and the cache
is what keeps that inside the plan's budget.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.request

PRO_BASE = "https://pro-api.coingecko.com/api/v3"
PUBLIC_BASE = "https://api.geckoterminal.com/api/v2"

TTL = {
    "trending": 30,
    "new": 30,
    "ohlcv": 120,
    "token": 300,
    "holders": 300,
    "trades": 120,
}


class Client:
    def __init__(self, api_key=None, min_interval=1.1):
        self.api_key = api_key if api_key is not None else os.environ.get(
            "COINGECKO_API_KEY", "")
        self.min_interval = min_interval
        self._cache = {}
        self._lock = threading.Lock()
        self._last_call = 0.0

    @property
    def source(self):
        return ("CoinGecko API (Analyst plan)" if self.api_key
                else "GeckoTerminal public API (CoinGecko)")

    # -- transport ------------------------------------------------------
    def _get(self, path, kind):
        now = time.time()
        with self._lock:
            hit = self._cache.get(path)
            if hit and hit[0] > now:
                return hit[1]
        if self.api_key:
            url = PRO_BASE + path
            headers = {"x-cg-pro-api-key": self.api_key,
                       "Accept": "application/json"}
        else:
            # The public GeckoTerminal layout drops the /onchain prefix
            # the Pro API uses; the payload shapes are identical.
            url = PUBLIC_BASE + path.replace("/onchain/", "/", 1)
            headers = {"Accept": "application/json"}
        # Reserve the next call slot under the lock, then sleep outside
        # it — holding the lock through the sleep would serialize every
        # concurrent request behind one call's pacing.
        with self._lock:
            now = time.time()
            slot = max(now, self._last_call + self.min_interval)
            wait = slot - now
            self._last_call = slot
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read())
        with self._lock:
            self._cache[path] = (time.time() + TTL.get(kind, 60), payload)
        return payload

    # -- endpoints ------------------------------------------------------
    def trending_pools(self, page=1):
        return self._get(f"/onchain/networks/solana/trending_pools"
                         f"?page={page}", "trending")

    def new_pools(self, page=1):
        return self._get(f"/onchain/networks/solana/new_pools"
                         f"?page={page}", "new")

    def pool_ohlcv(self, pool_address, timeframe="hour"):
        return self._get(f"/onchain/networks/solana/pools/{pool_address}"
                         f"/ohlcv/{timeframe}?limit=48", "ohlcv")

    def token_info(self, token_address):
        return self._get(f"/onchain/networks/solana/tokens/{token_address}"
                         f"/info", "token")

    def top_holders(self, token_address):
        return self._get(f"/onchain/networks/solana/tokens/{token_address}"
                         f"/top_holders", "holders")

    def pool_trades(self, pool_address):
        return self._get(f"/onchain/networks/solana/pools/{pool_address}"
                         f"/trades", "trades")
