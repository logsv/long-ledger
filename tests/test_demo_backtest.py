import tempfile
import unittest
from argparse import Namespace
from datetime import date
from pathlib import Path
from unittest import mock

from fixtures import AS_OF, annual_facts, cfg, db, prices, seed_company
from isa import backtest, charts, cli, demo, sellcheck, service
from isa.importers.market import import_prices
from isa.report import render


class DemoTest(unittest.TestCase):
    def test_demo_builds_scores_and_renders(self):
        for today in (date(2026, 11, 14), date(2027, 4, 2)):  # before and after a new financial year
            with tempfile.TemporaryDirectory() as t:
                c = demo.build(Path(t) / "demo.db", today)
                run = service.run(c, cfg(), today, record=False)
                labels = {s["symbol"]: s["label"] for s in run["signals"]}
                self.assertEqual(len(labels), 7)
                self.assertNotIn("INSUFFICIENT_DATA", labels.values())
                self.assertGreaterEqual(len(set(labels.values())), 3, labels)
                self.assertEqual(run["portfolio"]["reconciliation"], [])
                html = render(run, charts.portfolio_charts(c, run, cfg().thresholds, today),
                              sell=charts.sell_review_table(sellcheck.sell_candidates(c, cfg(), run, today)))
                self.assertIn("Banks and NBFCs", html)
                c.close()

    def test_demo_refuses_to_run_on_its_own_database(self):
        with mock.patch.object(cli, "db_path", return_value=cli.ROOT / "data" / "demo.db"):
            with self.assertRaises(cli.ImportError_):
                cli.cmd_demo(None, cfg(), Namespace())


class AddonTest(unittest.TestCase):
    def test_addons_are_off_by_default(self):
        args = Namespace(symbols=["ABC"], dry_run=True, top=None)
        for fn in (cli.cmd_apify_fundamentals, cli.cmd_tradingview):
            self.assertIn("add-on is off", fn(db(), cfg(), args)["error"])


class BacktestTest(unittest.TestCase):
    def setUp(self):
        self.conn = db()
        import_prices(self.conn, prices("NIFTY 500", 1000.0, 0.0002), "NIFTY 500", "t", is_index=True)
        seed_company(self.conn, "UPCO", "S", "I", annual_facts("UPCO", 1000, 0.18, 0.2, 0.01), prices("UPCO", 200.0, 0.0006))

    def test_returns_and_excess(self):
        r = backtest.run(self.conn, cfg(), start=date(2024, 1, 10), end=AS_OF)
        row = r["rows"][0]
        self.assertAlmostEqual(row["return"], 1.0006 ** 182 - 1, delta=0.001)
        self.assertAlmostEqual(row["excess"], 1.0006 ** 182 - 1.0002 ** 182, delta=0.001)
        self.assertEqual(sum(g["signals"] for g in r["by_label"].values()), r["signals"])
        self.assertIn("Too few signals", r["caveats"][0])
        self.assertLessEqual(r["dates"][-1], "2026-05-16")  # room for the full horizon

    def test_label_never_sees_later_facts_or_its_entry_price(self):
        before = backtest.run(self.conn, cfg(), start=date(2025, 1, 10), end=date(2025, 12, 31))["rows"][0]
        self.conn.execute("UPDATE price_daily SET close = close * 5 WHERE symbol = 'UPCO' AND date > '2025-01-10'")
        self.conn.execute("UPDATE fundamental_fact SET value = value * 9 WHERE published_at > '2025-01-10'")
        after = backtest.run(self.conn, cfg(), start=date(2025, 1, 10), end=date(2025, 12, 31))["rows"][0]
        self.assertEqual((before["label"], before["composite"]), (after["label"], after["composite"]))
        self.assertEqual(before["return"], after["return"])  # entry is the next close, also x5

    def test_split_is_not_a_loss(self):
        self.conn.execute("UPDATE price_daily SET close = close / 2 WHERE symbol = 'UPCO' AND date >= '2025-03-03'")
        self.conn.execute("INSERT INTO corporate_action(symbol, ex_date, kind, ratio, source)"
                          " VALUES ('UPCO', '2025-03-03', 'split', 2, 't')")
        row = backtest.run(self.conn, cfg(), start=date(2025, 1, 10), end=date(2025, 12, 31))["rows"][0]
        self.assertGreater(row["return"], 0)

    def test_rank_correlation(self):
        self.assertEqual(backtest.rank_correlation([1, 2, 3], [10, 20, 30]), 1.0)
        self.assertEqual(backtest.rank_correlation([1, 2, 3], [3, 2, 1]), -1.0)
        self.assertIsNone(backtest.rank_correlation([1, 1, 1], [3, 2, 1]))

    def test_needs_data(self):
        self.assertIn("error", backtest.run(db(), cfg()))


if __name__ == "__main__":
    unittest.main()
