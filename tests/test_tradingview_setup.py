"""TradingView cross-check and prices, setup-status and the terminal setup commands.

Offline: a fake opener stands in for Apify and MemoryStore for the Keychain.
The item shape is a trimmed copy of the actor's real output for a public
example (RELIANCE), captured 2026-12-04.
"""

import io
import json
import os
import tempfile
import unittest
from argparse import Namespace
from datetime import datetime, time
from pathlib import Path

from fixtures import cfg_with_addons as cfg, db
from isa import cli
from isa.brokers import fivepaisa as fp
from isa.brokers.fivepaisa import IST
from isa.brokers.keychain import MemoryStore
from isa.config import set_env_values
from isa.importers import apify_client
from isa.importers import tradingview as tv
from isa.importers.facts import import_facts
from isa.importers.market import import_prices

AFTER = time(15, 35)


def tv_item(ticker="RELIANCE", **over):
    it = {"symbol": f"NSE:{ticker}", "exchange": "NSE", "ticker": ticker, "market": "india",
          "scrapedAt": "2026-12-04T10:30:25+00:00", "description": "Reliance Industries Limited",
          "open": 1335.5, "high": 1336.7, "low": 1324.0, "close": 1329.7, "volume": 3155444,
          "total_revenue_fy": 10557800000000, "net_income_fy": 807750000000}
    it.update(over)
    return it


def seed_facts(conn, symbol="RELIANCE"):
    rows = []
    for pe, rev, pat in (("2025-03-31", 962820, 81309), ("2026-03-31", 1055780, 95754)):
        rows += [{"symbol": symbol, "metric": "revenue", "period_end": pe, "published_at": "2026-05-01", "value": rev},
                 {"symbol": symbol, "metric": "pat", "period_end": pe, "published_at": "2026-05-01", "value": pat}]
    import_facts(conn, rows, "test-export", extracted_by="import")


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class Opener:
    def __init__(self, payload):
        self.payload, self.requests = payload, []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        return FakeResponse(json.dumps(self.payload).encode())


class ClientTest(unittest.TestCase):
    def test_only_allowed_actors_get_a_url(self):
        self.assertTrue(tv.RUN_URL.startswith("https://api.apify.com/v2/acts/scrapix~tradingview-screener/"))
        with self.assertRaises(apify_client.ApifyError):
            apify_client.run_url("someone/else")

    def test_symbols_and_columns(self):
        inp = tv.build_input(["RELIANCE", "500325"])
        self.assertEqual(inp["symbols"], ["NSE:RELIANCE", "BSE:500325"])
        self.assertEqual(inp["markets"], ["india"])
        self.assertIn("total_revenue_fy", inp["columns"])


class CrossCheckTest(unittest.TestCase):
    def test_year_is_anchored_on_revenue_so_a_neighbouring_year_cannot_hide_a_gap(self):
        conn = db()
        seed_facts(conn)
        checks, skipped = tv.cross_check(conn, [tv_item()], ["RELIANCE"], 2.0, "2026-12-04T16:00:00+05:30")
        by = {c["metric"]: c for c in checks}
        self.assertEqual((by["revenue"]["status"], by["revenue"]["period_end"]), ("match", "2026-03-31"))
        self.assertEqual(by["revenue"]["external"], 1055780.0)  # rupees -> crore
        # The real case: TradingView's 80,775 cr sits 0.66% from the stored FY25 PAT, but revenue says its
        # "fy" is FY26, where the stored PAT is 95,754 cr -> a mismatch for FY26, not a false FY25 match.
        self.assertEqual((by["pat"]["status"], by["pat"]["period_end"]), ("mismatch", "2026-03-31"))
        self.assertGreater(by["pat"]["diff_pct"], 15)
        self.assertEqual(skipped, [])
        self.assertEqual(len(tv.latest_checks(conn, "RELIANCE")), 2)

    def test_period_unclear_when_revenue_matches_no_stored_year(self):
        conn = db()
        seed_facts(conn)
        checks, _ = tv.cross_check(conn, [tv_item(total_revenue_fy=12000000000000)], ["RELIANCE"], 2.0, "t")
        self.assertEqual({c["status"] for c in checks}, {"period_unclear"})

    def test_real_disagreement_is_a_mismatch_and_nothing_becomes_a_fact(self):
        conn = db()
        seed_facts(conn)
        before = conn.execute("SELECT COUNT(*) FROM fundamental_fact").fetchone()[0]
        checks, _ = tv.cross_check(conn, [tv_item(net_income_fy=500000000000)], ["RELIANCE"], 2.0, "t")
        self.assertEqual({c["metric"]: c["status"] for c in checks}["pat"], "mismatch")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM fundamental_fact").fetchone()[0], before)

    def test_unrequested_symbol_and_no_stored_value(self):
        conn = db()
        checks, skipped = tv.cross_check(conn, [tv_item("EVIL"), tv_item("NEWCO")], ["NEWCO"], 2.0, "t")
        self.assertEqual({c["status"] for c in checks}, {"no_stored_value"})
        self.assertEqual(skipped[0]["reason"], "not one of the requested symbols")

    def test_rerun_replaces_the_previous_check(self):
        conn = db()
        seed_facts(conn)
        tv.cross_check(conn, [tv_item(net_income_fy=1)], ["RELIANCE"], 2.0, "t1")
        tv.cross_check(conn, [tv_item()], ["RELIANCE"], 2.0, "t2")
        rows = tv.latest_checks(conn, "RELIANCE")
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["checked_at"] == "t2" for r in rows))


class PricesTest(unittest.TestCase):
    def at(self, y, m, d, hh, mm):
        return datetime(y, m, d, hh, mm, tzinfo=IST)

    def test_before_close_and_weekend_store_nothing(self):
        conn = db()
        self.assertEqual(tv.fill_prices(conn, [tv_item()], ["RELIANCE"], self.at(2026, 12, 4, 10, 30), AFTER)["stored"], [])
        self.assertEqual(tv.fill_prices(conn, [tv_item()], ["RELIANCE"], self.at(2026, 12, 5, 18, 0), AFTER)["stored"], [])

    def test_after_close_fills_only_missing_prices(self):
        conn = db()
        import_prices(conn, [{"date": "2026-12-04", "close": 2540.0}], symbol="TCS", source="kite")
        res = tv.fill_prices(conn, [tv_item(), tv_item("TCS", close=2548.3)], ["RELIANCE", "TCS"],
                             self.at(2026, 12, 4, 16, 0), AFTER)
        self.assertEqual(res["stored"], ["RELIANCE"])
        self.assertEqual(conn.execute("SELECT close FROM price_daily WHERE symbol='TCS'").fetchone()[0], 2540.0)
        self.assertEqual(conn.execute("SELECT source FROM price_daily WHERE symbol='RELIANCE'").fetchone()[0], "tradingview")

    def test_holiday_bar_identical_to_last_day_is_skipped(self):
        conn = db()
        import_prices(conn, [{"date": "2026-12-03", "close": 1329.7, "volume": 3155444}], symbol="RELIANCE", source="kite")
        res = tv.fill_prices(conn, [tv_item()], ["RELIANCE"], self.at(2026, 12, 4, 16, 0), AFTER)
        self.assertEqual(res["stored"], [])
        self.assertIn("holiday", res["skipped"][0]["reason"])


class TradingviewCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["ISA_DATA_DIR"] = self.tmp.name + "/ledger"
        self.conn = db()

    def tearDown(self):
        os.environ.pop("ISA_DATA_DIR", None)
        self.tmp.cleanup()

    def args(self, **kw):
        return Namespace(**{**dict(symbols=["RELIANCE"], top=0, dry_run=False, no_prices=False), **kw})

    def test_dry_run_and_missing_token_call_nothing(self):
        op = Opener([tv_item()])
        self.assertTrue(cli.cmd_tradingview(self.conn, cfg(), self.args(dry_run=True), store=MemoryStore(), opener=op)["dry_run"])
        self.assertIn("apify-token set", cli.cmd_tradingview(self.conn, cfg(), self.args(), store=MemoryStore(), opener=op)["error"])
        self.assertEqual(op.requests, [])

    def test_full_run_checks_saves_raw_and_shows_in_analyze_data(self):
        seed_facts(self.conn)
        op = Opener([tv_item()])
        res = cli.cmd_tradingview(self.conn, cfg(), self.args(), store=MemoryStore({apify_client.APIFY_TOKEN_ITEM: "t"}),
                                  opener=op, now=datetime(2026, 12, 4, 16, 0, tzinfo=IST))
        self.assertEqual(res["matches"], 1)  # revenue
        self.assertEqual([(m["metric"], m["period_end"]) for m in res["mismatches"]], [("pat", "2026-03-31")])
        self.assertEqual(res["prices_stored"], ["RELIANCE"])
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, "imports", "tradingview", res["raw_file"])))
        self.assertEqual(op.requests[0].get_header("Authorization"), "Bearer t")
        self.assertEqual(len(cli.cmd_cross_check(self.conn, cfg(), Namespace(symbol="RELIANCE"))["checks"]), 2)


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.saved = {k: os.environ.pop(k, None) for k in cli.FIVEPAISA_SETTINGS}
        self.tmp = tempfile.TemporaryDirectory()
        self.env = Path(self.tmp.name) / ".env"

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_status_lists_what_is_missing_without_values(self):
        res = cli.cmd_setup_status(None, cfg(), Namespace(), store=MemoryStore())
        self.assertEqual(res["ready"], {"apify": False, "tradingview": False, "fivepaisa": False})
        self.assertEqual(res["run_in_your_terminal"],
                         ["python3 tools/isa.py apify-token set", "python3 tools/isa.py fivepaisa setup"])

    def test_status_after_setup_asks_only_for_login(self):
        for k in cli.FIVEPAISA_SETTINGS:
            os.environ[k] = "x"
        store = MemoryStore({apify_client.APIFY_TOKEN_ITEM: "t", fp.ENCRYPTION_KEY_ITEM: "k"})
        res = cli.cmd_setup_status(None, cfg(), Namespace(), store=store)
        self.assertEqual(res["run_in_your_terminal"], ["python3 tools/isa.py fivepaisa login"])
        self.assertNotIn('"t"', json.dumps(res))

    def test_fivepaisa_setup_writes_env_and_keychain(self):
        self.env.write_text("# my settings\nOTHER=1\nFIVEPAISA_USER_ID=old\n", encoding="utf-8")
        answers = iter(["UK1", "", "CC1", "ENCKEY"])  # Enter keeps the existing user id
        os.environ["FIVEPAISA_USER_ID"] = "old"
        store = MemoryStore()
        res = cli._fivepaisa_setup(store, ask=lambda prompt, secret: next(answers), env_path=self.env)
        self.assertTrue(res["configured"])
        text = self.env.read_text(encoding="utf-8")
        self.assertIn("# my settings\nOTHER=1\nFIVEPAISA_USER_ID=old\n", text)
        self.assertIn("FIVEPAISA_USER_KEY=UK1", text)
        self.assertNotIn("ENCKEY", text)  # the secret never touches .env
        self.assertEqual(store.get(fp.ENCRYPTION_KEY_ITEM), "ENCKEY")
        self.assertNotIn("ENCKEY", json.dumps(res))

    def test_fivepaisa_setup_writes_nothing_when_a_required_value_is_missing(self):
        answers = iter(["", "", "", ""])
        res = cli._fivepaisa_setup(MemoryStore(), ask=lambda p, s: next(answers), env_path=self.env)
        self.assertIn("required", res["error"])
        self.assertFalse(self.env.exists())

    def test_setup_refuses_without_a_terminal(self):
        import sys
        old = sys.stdin
        sys.stdin = io.StringIO("")
        try:
            res = cli._fivepaisa_setup(MemoryStore())
        finally:
            sys.stdin = old
        self.assertIn("own terminal", res["error"])

    def test_set_env_values_keeps_other_lines(self):
        self.env.write_text("A=1\n#B=2\nC=3\n", encoding="utf-8")
        set_env_values({"C": "9", "D": "4", "E": ""}, self.env)
        self.assertEqual(self.env.read_text(encoding="utf-8"), "A=1\n#B=2\nC=9\nD=4\n")
        os.environ.pop("C", None), os.environ.pop("D", None)


if __name__ == "__main__":
    unittest.main()
