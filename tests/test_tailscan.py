import json
import os
import unittest
from datetime import datetime, timedelta, timezone

import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tailscan.model import parse_pools, parse_pool, Pool
from tailscan.risk import assess

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)


def make_pool(**kw):
    base = dict(address="P", name="T / SOL", dex="raydium",
                base_token="TOK", quote_token="SOL",
                price_usd=0.01, reserve_usd=100_000.0, fdv_usd=1_000_000.0,
                market_cap_usd=1_000_000.0,
                created_at=NOW - timedelta(days=40),
                volume_h24=200_000.0, change_h1=2.0, change_h24=10.0,
                buys_h24=500, sells_h24=480, buyers_h24=400, sellers_h24=390)
    base.update(kw)
    return Pool(**base)


class ParseFixtures(unittest.TestCase):
    def test_real_payloads_parse(self):
        for name in ("trending_pools_raw", "new_pools_raw"):
            payload = json.load(open(os.path.join(FIX, name + ".json")))
            pools, skipped = parse_pools(payload)
            self.assertEqual(len(pools), 20, name)
            self.assertEqual(skipped, 0, name)
            for p in pools:
                self.assertTrue(p.address)
            # the API omits reserve for some pools; most must carry it
            with_reserve = [p for p in pools if p.reserve_usd is not None]
            self.assertGreaterEqual(len(with_reserve), 15, name)

    def test_bad_records_counted_not_fatal(self):
        pools, skipped = parse_pools({"data": [{"nope": 1},
                                               {"attributes": {}},
                                               {"attributes": {"address": "x"}}]})
        self.assertEqual(len(pools), 1)
        self.assertEqual(skipped, 2)

    def test_missing_payload_shape_raises(self):
        with self.assertRaises(ValueError):
            parse_pools({"nope": []})


class RiskEngine(unittest.TestCase):
    def test_healthy_pool_is_established(self):
        r = assess(make_pool(), now=NOW)
        self.assertEqual(r.band, "Established")
        self.assertEqual(r.missing, ())
        self.assertEqual(len(r.signals), 6)

    def test_rug_shaped_pool_is_high_risk(self):
        rug = make_pool(reserve_usd=800.0, volume_h24=900_000.0,
                        fdv_usd=50_000_000.0, market_cap_usd=400_000.0,
                        created_at=NOW - timedelta(minutes=20),
                        buys_h24=30, sells_h24=900, change_h24=2400.0)
        r = assess(rug, now=NOW)
        self.assertEqual(r.band, "High-risk")
        self.assertLess(r.score, 25)

    def test_missing_data_is_neutral_not_zero(self):
        thin = make_pool(fdv_usd=None, market_cap_usd=None)
        r = assess(thin, now=NOW)
        self.assertIn("FDV / market cap", r.missing)
        # five remaining signals are all healthy -> still Established
        self.assertEqual(r.band, "Established")

    def test_parabolic_move_is_flagged_not_praised(self):
        r = assess(make_pool(change_h24=900.0), now=NOW)
        mom = [s for s in r.signals if s.name == "Price change (24h)"][0]
        self.assertLessEqual(mom.points, 5)
        self.assertIn("parabolic", mom.note)


class Calibration(unittest.TestCase):
    def test_case_studies_discriminate(self):
        from tailscan.calibration import case_studies
        d = case_studies()
        self.assertEqual(len(d["strongest"]), 3)
        self.assertEqual(len(d["weakest"]), 3)
        self.assertGreater(d["strongest"][-1]["score"],
                           d["weakest"][0]["score"])
        self.assertTrue(all(c["band"] == "Established"
                            for c in d["strongest"]))


class McpSurface(unittest.TestCase):
    def test_tools_list_and_initialize(self):
        import mcp_server
        init = mcp_server.handle({"method": "initialize", "id": 1})
        self.assertEqual(init["result"]["serverInfo"]["name"], "tailscan")
        tools = mcp_server.handle({"method": "tools/list", "id": 2})
        names = [t["name"] for t in tools["result"]["tools"]]
        self.assertEqual(names, ["screen_pools", "token_report"])

    def test_unknown_tool_is_an_error_result(self):
        import mcp_server
        out = mcp_server.handle({"method": "tools/call", "id": 3,
                                 "params": {"name": "nope", "arguments": {}}})
        self.assertTrue(out["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
