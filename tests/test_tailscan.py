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


class CoverageDiscount(unittest.TestCase):
    def test_sparse_record_is_discounted(self):
        # only liquidity + age available, both perfect: raw would be 100
        sparse = make_pool(reserve_usd=500_000.0, volume_h24=None,
                           fdv_usd=None, market_cap_usd=None,
                           buys_h24=None, sells_h24=None, change_h24=None)
        r = assess(sparse, now=NOW)
        self.assertEqual(len(r.signals), 2)
        self.assertLessEqual(r.score, 50.0)
        self.assertEqual(r.band, "Watch")

    def test_full_record_undiscounted(self):
        r = assess(make_pool(), now=NOW)
        self.assertEqual(r.coverage, 1.0)


class Verdict(unittest.TestCase):
    def test_healthy_pool_verdict_names_band(self):
        import app
        v = app.verdict_for(assess(make_pool(), now=NOW))
        self.assertTrue(v.startswith("Established"), v)

    def test_rug_verdict_leads_with_the_drag(self):
        import app
        rug = make_pool(reserve_usd=800.0, volume_h24=900_000.0,
                        fdv_usd=50_000_000.0, market_cap_usd=400_000.0,
                        created_at=NOW - timedelta(minutes=20),
                        buys_h24=30, sells_h24=900, change_h24=2400.0)
        v = app.verdict_for(assess(rug, now=NOW))
        self.assertTrue(v.startswith("High-risk"), v)
        self.assertIn("negligible liquidity", v)

    def test_no_data_verdict_says_so(self):
        import app
        empty = make_pool(reserve_usd=None, volume_h24=None, fdv_usd=None,
                          market_cap_usd=None, buys_h24=None, sells_h24=None,
                          change_h24=None, created_at=None)
        v = app.verdict_for(assess(empty, now=NOW))
        self.assertIn("no signal data", v)


class HttpSurface(unittest.TestCase):
    """End-to-end handler tests with a stubbed upstream client."""

    @classmethod
    def setUpClass(cls):
        import threading
        from http.server import ThreadingHTTPServer
        import app

        fixture = json.load(open(os.path.join(
            FIX, "trending_pools_raw.json")))

        class Stub:
            source = "stub"

            def trending_pools(self, page=1):
                return fixture

            def new_pools(self, page=1):
                return fixture

            def _get(self, path, kind):
                return {"data": fixture["data"][0]}

            def pool_ohlcv(self, addr):
                raise RuntimeError("no chart in stub")

            def top_holders(self, addr):
                raise RuntimeError("no holders in stub")

            def pool_trades(self, addr):
                raise RuntimeError("no trades in stub")

        cls._app = app
        cls._real = app.CLIENT
        app.CLIENT = Stub()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls._app.CLIENT = cls._real

    def get(self, path):
        import urllib.request, urllib.error
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}{path}", timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_health_and_pools_ok(self):
        status, body = self.get("/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        status, body = self.get("/api/pools?view=trending")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["pools"]), 20)
        self.assertIn("slippage_hint", body["pools"][0])
        self.assertIn("coverage", body["pools"][0])
        self.assertIn("verdict", body["pools"][0])
        self.assertTrue(body["pools"][0]["verdict"])

    def test_bad_view_400_and_unknown_404(self):
        self.assertEqual(self.get("/api/pools?view=nope")[0], 400)
        self.assertEqual(self.get("/nope")[0], 404)
        self.assertEqual(self.get("/api/token")[0], 400)

    def test_calibration_ok(self):
        status, body = self.get("/api/calibration")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["strongest"]), 3)


class UpstreamFailure(unittest.TestCase):
    def test_broken_upstream_is_502_json(self):
        import threading, urllib.request, urllib.error
        from http.server import ThreadingHTTPServer
        import app

        class Broken:
            source = "stub"
            def trending_pools(self, page=1):
                raise RuntimeError("upstream down")
            def new_pools(self, page=1):
                raise RuntimeError("upstream down")

        real = app.CLIENT
        app.CLIENT = Broken()
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/pools?view=trending",
                    timeout=5)
            self.assertEqual(ctx.exception.code, 502)
            body = json.loads(ctx.exception.read())
            self.assertIn("upstream", body["error"])
        finally:
            server.shutdown()
            app.CLIENT = real


class ClientCache(unittest.TestCase):
    def test_second_call_within_ttl_hits_cache(self):
        import tailscan.client as client_mod

        calls = {"n": 0}

        class Resp:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return b'{"data": []}'

        def fake_urlopen(req, timeout=None):
            calls["n"] += 1
            return Resp()

        real = client_mod.urllib.request.urlopen
        client_mod.urllib.request.urlopen = fake_urlopen
        try:
            c = client_mod.Client(api_key="test", min_interval=0)
            c._get("/onchain/networks/solana/trending_pools", "trending")
            c._get("/onchain/networks/solana/trending_pools", "trending")
            self.assertEqual(calls["n"], 1)
        finally:
            client_mod.urllib.request.urlopen = real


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
