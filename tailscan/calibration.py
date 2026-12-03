"""Calibration case studies.

Real pools captured from the live CoinGecko onchain API on 2026-12-03,
stored verbatim as test fixtures, and scored by the shipped engine as of
the capture moment. The point is discrimination, shown not claimed: the
same constants that score the live demo produced these bands on real
long-tail data — strong pools at the top, dead and dangerous ones at the
bottom. Scores are frozen at capture time so the page cannot drift.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from .model import parse_pools
from .risk import assess

CAPTURED_AT = "2026-12-03T19:15:00Z"
_NOW = datetime(2026, 12, 3, 19, 15, tzinfo=timezone.utc)
_FIXTURES = ("trending_pools_raw.json", "new_pools_raw.json")


def _fixture_dir():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "..", "tests", "fixtures")


def case_studies(per_band=3):
    pools = []
    for name in _FIXTURES:
        with open(os.path.join(_fixture_dir(), name)) as fh:
            parsed, _ = parse_pools(json.load(fh))
        pools.extend(parsed)
    scored = [(assess(p, now=_NOW), p) for p in pools]
    scored.sort(key=lambda rp: rp[0].score, reverse=True)
    top = scored[:per_band]
    bottom = scored[-per_band:]
    def dump(rp):
        r, p = rp
        return {"name": p.name, "score": r.score, "band": r.band,
                "signals": [{"name": s.name, "value": s.value,
                             "points": s.points, "weight": s.weight,
                             "note": s.note} for s in r.signals]}
    return {"captured_at": CAPTURED_AT,
            "strongest": [dump(rp) for rp in top],
            "weakest": [dump(rp) for rp in bottom]}
