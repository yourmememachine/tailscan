"""TailScan risk engine.

Deterministic and transparent by design: every pool gets a 0–100 score
built from named signals, and every signal reports its raw value and the
reason it moved the score. There is no hidden model — the weights below
are the whole method, and the README discloses them.

A missing input never counts for or against a pool; it is reported as
"not available" so a thin record cannot masquerade as a clean one.
"""
from __future__ import annotations

import dataclasses

# --- disclosed weights (points of 100) -------------------------------------
W_LIQUIDITY = 25
W_AGE = 15
W_VOLUME_RATIO = 15
W_DILUTION = 15
W_FLOW = 15
W_MOMENTUM = 15

BAND_ESTABLISHED = 70   # score >= 70
BAND_WATCH = 40         # 40 <= score < 70; below 40 is high-risk


@dataclasses.dataclass(frozen=True)
class Signal:
    name: str
    value: str          # the raw evidence, formatted for display
    points: float       # points earned of the signal's weight
    weight: float
    note: str           # why it earned what it earned


@dataclasses.dataclass(frozen=True)
class Report:
    score: float
    band: str           # "Established" | "Watch" | "High-risk"
    signals: tuple      # of Signal, in fixed order
    missing: tuple      # names of signals with no data
    coverage: float = 1.0   # share of the six signals that had data


def _band(score):
    if score >= BAND_ESTABLISHED:
        return "Established"
    if score >= BAND_WATCH:
        return "Watch"
    return "High-risk"


def _liquidity(pool):
    v = pool.reserve_usd
    if v is None:
        return None
    if v >= 250_000:
        p, note = 25.0, "deep liquidity for a long-tail pool"
    elif v >= 50_000:
        p, note = 19.0, "workable liquidity"
    elif v >= 10_000:
        p, note = 11.0, "thin liquidity — small sells move the price"
    elif v >= 2_000:
        p, note = 5.0, "very thin liquidity"
    else:
        p, note = 0.0, "negligible liquidity — exit may be impossible"
    return Signal("Liquidity", f"${v:,.0f} reserve", p, W_LIQUIDITY, note)


def _age(pool, now=None):
    h = pool.age_hours(now)
    if h is None:
        return None
    if h >= 24 * 30:
        p, note = 15.0, "seasoned pool (30d+)"
    elif h >= 24 * 7:
        p, note = 12.0, "survived its first week"
    elif h >= 24:
        p, note = 8.0, "more than a day old"
    elif h >= 1:
        p, note = 4.0, "hours old — most new pools die here"
    else:
        p, note = 1.0, "under an hour old"
    label = f"{h / 24:.1f} days" if h >= 48 else f"{h:.1f} hours"
    return Signal("Pool age", label, p, W_AGE, note)


def _volume_ratio(pool):
    if pool.volume_h24 is None or not pool.reserve_usd:
        return None
    r = pool.volume_h24 / pool.reserve_usd
    if r > 25:
        p, note = 2.0, "volume dwarfs liquidity — churn or wash pattern"
    elif r > 10:
        p, note = 6.0, "very hot relative to liquidity"
    elif r >= 0.3:
        p, note = 15.0, "active trading against real depth"
    elif r >= 0.05:
        p, note = 9.0, "quiet but trading"
    else:
        p, note = 4.0, "almost no trading"
    return Signal("Volume / liquidity (24h)", f"{r:.1f}x", p,
                  W_VOLUME_RATIO, note)


def _dilution(pool):
    if not pool.fdv_usd or not pool.market_cap_usd:
        return None
    r = pool.fdv_usd / pool.market_cap_usd
    if r >= 5:
        p, note = 1.0, "FDV is 5x+ the market cap — heavy unlock overhang"
    elif r >= 2:
        p, note = 6.0, "FDV well above market cap — dilution ahead"
    elif r >= 1.2:
        p, note = 11.0, "some unissued supply"
    else:
        p, note = 15.0, "supply essentially fully circulating"
    return Signal("FDV / market cap", f"{r:.2f}x", p, W_DILUTION, note)


def _flow(pool):
    b, s = pool.buys_h24, pool.sells_h24
    if b is None or s is None or (b + s) == 0:
        return None
    share = b / (b + s)
    if share >= 0.65:
        p, note = 13.0, "buyers dominant — demand, but chase risk"
    elif share >= 0.45:
        p, note = 15.0, "balanced two-way flow"
    elif share >= 0.30:
        p, note = 7.0, "sellers outweigh buyers"
    else:
        p, note = 2.0, "distribution — holders exiting"
    return Signal("Buy share of trades (24h)", f"{share:.0%} ({b} buys / {s} sells)",
                  p, W_FLOW, note)


def _momentum(pool):
    v = pool.change_h24
    if v is None:
        return None
    if v > 500:
        p, note = 1.0, "parabolic (+500%+) — late entries fund the exit"
    elif v > 150:
        p, note = 5.0, "extreme run in 24h"
    elif v > -50:
        p, note = 13.0, "no extreme move"
    elif v > -85:
        p, note = 6.0, "steep drawdown"
    else:
        p, note = 1.0, "collapsed in 24h"
    return Signal("Price change (24h)", f"{v:+.0f}%", p, W_MOMENTUM, note)


def assess(pool, now=None):
    """Score one pool. Returns a Report with every signal's evidence."""
    builders = [
        ("Liquidity", lambda: _liquidity(pool)),
        ("Pool age", lambda: _age(pool, now)),
        ("Volume / liquidity (24h)", lambda: _volume_ratio(pool)),
        ("FDV / market cap", lambda: _dilution(pool)),
        ("Buy share of trades (24h)", lambda: _flow(pool)),
        ("Price change (24h)", lambda: _momentum(pool)),
    ]
    signals, missing = [], []
    earned = possible = 0.0
    for name, build in builders:
        sig = build()
        if sig is None:
            missing.append(name)
            continue
        signals.append(sig)
        earned += sig.points
        possible += sig.weight
    # Renormalize over the signals that had data, so a missing field is
    # neutral rather than a silent zero — then discount for thin coverage:
    # a pool scored on two signals must not outrank one scored on six.
    raw = 100.0 * earned / possible if possible else 0.0
    coverage = len(signals) / 6.0
    factor = 1.0 if len(signals) >= 4 else max(0.5, len(signals) / 4.0)
    score = round(raw * factor, 1)
    return Report(score=score, band=_band(score),
                  signals=tuple(signals), missing=tuple(missing),
                  coverage=round(coverage, 2))
