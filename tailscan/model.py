"""Canonical pool record parsed from CoinGecko onchain API payloads.

The API speaks JSON:API: each pool carries an attributes dict and
relationships to its base/quote tokens and its DEX. Parsing is strict about
the fields the risk engine needs and tolerant of everything else — a field
the API omits becomes None, never a guessed number.
"""
from __future__ import annotations

import dataclasses
from datetime import datetime, timezone


def _f(value):
    """Parse an API numeric (string or number) to float, else None."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_ts(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


@dataclasses.dataclass(frozen=True)
class Pool:
    address: str
    name: str
    dex: str | None
    base_token: str | None      # token address
    quote_token: str | None
    price_usd: float | None
    reserve_usd: float | None   # liquidity
    fdv_usd: float | None
    market_cap_usd: float | None
    created_at: datetime | None
    volume_h24: float | None
    change_h1: float | None
    change_h24: float | None
    buys_h24: int | None
    sells_h24: int | None
    buyers_h24: int | None
    sellers_h24: int | None

    def age_hours(self, now=None):
        if self.created_at is None:
            return None
        now = now or datetime.now(timezone.utc)
        return (now - self.created_at).total_seconds() / 3600.0


def parse_pool(raw):
    """One JSON:API pool object -> Pool. Raises ValueError on a bad record."""
    if not isinstance(raw, dict) or not isinstance(raw.get("attributes"), dict):
        raise ValueError("pool record has no attributes object")
    a = raw["attributes"]
    if not a.get("address"):
        raise ValueError("pool record has no address")
    rel = raw.get("relationships") or {}

    def rel_id(key):
        node = (rel.get(key) or {}).get("data") or {}
        rid = node.get("id")
        if isinstance(rid, str) and "_" in rid:
            return rid.split("_", 1)[1]
        return rid

    tx = (a.get("transactions") or {}).get("h24") or {}
    pc = a.get("price_change_percentage") or {}
    vol = a.get("volume_usd") or {}
    return Pool(
        address=a["address"],
        name=a.get("name") or "",
        dex=rel_id("dex"),
        base_token=rel_id("base_token"),
        quote_token=rel_id("quote_token"),
        price_usd=_f(a.get("base_token_price_usd")),
        reserve_usd=_f(a.get("reserve_in_usd")),
        fdv_usd=_f(a.get("fdv_usd")),
        market_cap_usd=_f(a.get("market_cap_usd")),
        created_at=_parse_ts(a.get("pool_created_at")),
        volume_h24=_f(vol.get("h24")),
        change_h1=_f(pc.get("h1")),
        change_h24=_f(pc.get("h24")),
        buys_h24=tx.get("buys"),
        sells_h24=tx.get("sells"),
        buyers_h24=tx.get("buyers"),
        sellers_h24=tx.get("sellers"),
    )


def parse_pools(payload):
    """A full API page -> (pools, skipped). Bad records are counted, not hidden."""
    data = (payload or {}).get("data")
    if not isinstance(data, list):
        raise ValueError("payload has no data list")
    pools, skipped = [], 0
    for raw in data:
        try:
            pools.append(parse_pool(raw))
        except ValueError:
            skipped += 1
    return pools, skipped
