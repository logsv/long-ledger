"""Splits and bonuses: per-share facts, prices and thesis conditions share one basis."""

import contextlib
import io
import json
import os
import tempfile
import unittest

from fixtures import AS_OF, annual_facts, cfg, db, prices, seed_company
from isa import cli
from isa.engine import scoring
from isa.engine.base import Data


def action(conn, symbol, ex, ratio, kind="bonus"):
    conn.execute("INSERT INTO corporate_action(symbol, ex_date, kind, ratio, source) VALUES (?, ?, ?, ?, 'test')",
                 (symbol, ex, kind, ratio))


def keys(r):
    return {e["key"]: e for b in r["blocks"].values() for e in b["evidence"]}


class SplitTest(unittest.TestCase):
    def setUp(self):
        self.conn = db()
        self.base = annual_facts("BASE", 1000, 0.18, 0.20, 0.01)
        seed_company(self.conn, "BASE", "S", "One", self.base, prices("BASE", 200.0, 0.0))
        self.want = self.score("BASE")

    def score(self, s, **kw):
        return scoring.evaluate(self.conn, cfg(), s, AS_OF, **kw)

    def seed(self, sym, change=lambda f: None, px=None):
        facts = [{**f, "symbol": sym} for f in self.base]
        for f in facts:
            change(f)
        seed_company(self.conn, sym, "S", sym, facts, px or prices(sym, 100.0, 0.0))

    def same_as_base(self, sym):
        got = self.score(sym)
        self.assertEqual((got["label"], got["composite"]), (self.want["label"], self.want["composite"]))
        a, b = got["blocks"]["valuation"]["extra"]["multiples"], self.want["blocks"]["valuation"]["extra"]["multiples"]
        for k in a:
            self.assertAlmostEqual(a[k], b[k], delta=0.02)

    @staticmethod
    def halve(f, eps_from, shares_from):
        """A 1:1 bonus as filings show it from the given years on."""
        if f["metric"] == "eps" and f["period_end"] >= eps_from:
            f["value"] /= 2
        if f["metric"] == "shares_outstanding" and f["period_end"] >= shares_from:
            f["value"] *= 2

    def test_split_after_latest_results(self):
        self.seed("LATE")  # every filing predates the split; prices are already post-split
        action(self.conn, "LATE", "2026-08-24", 2.0, "split")
        self.same_as_base("LATE")

    def test_bonus_with_eps_not_restated(self):
        self.seed("RAW", lambda f: self.halve(f, "2025-03-31", "2025-03-31"))
        action(self.conn, "RAW", "2024-10-01", 2.0)
        self.same_as_base("RAW")

    def test_bonus_with_prior_year_eps_restated(self):
        def change(f):
            self.halve(f, "2024-03-31", "2025-03-31")
            if f["period_end"] == "2024-03-31" and f["metric"] in ("eps", "shares_outstanding"):
                f["published_at"] = "2025-05-20"  # FY24 as shown in the FY25 results, after the bonus
        self.seed("RESTATED", change)
        action(self.conn, "RESTATED", "2024-10-01", 2.0)
        d = Data(self.conn, AS_OF)
        for m in ("eps", "shares_outstanding"):
            want = [v / 2 if m == "eps" else v * 2 for _, v, _ in d.series("BASE", m)]
            for (_, got, _), w in zip(d.series("RESTATED", m), want):
                self.assertAlmostEqual(got, w, places=3)

    def test_unrecorded_bonus_is_not_scored(self):
        self.seed("HIDDEN", lambda f: self.halve(f, "2025-03-31", "2025-03-31"))
        d = Data(self.conn, AS_OF)
        self.assertEqual(d.share_break("HIDDEN")["period_end"], "2025-03-31")
        k = keys(self.score("HIDDEN"))
        self.assertIsNone(k["share_dilution_cagr"]["points"])
        self.assertIn("not recorded", k["share_dilution_cagr"]["text"])
        self.assertTrue(all(e["points"] is None for n, e in k.items() if n.startswith("eps_cagr")))
        self.assertNotIn("pe_percentile", k)
        self.assertNotIn("peg", k)

    def test_real_share_issue_still_counts_as_dilution(self):
        def change(f):
            if f["period_end"] >= "2025-03-31":
                if f["metric"] == "shares_outstanding":
                    f["value"] *= 2
                elif f["metric"] == "eps":
                    f["value"] /= 2
                elif f["metric"] == "total_equity":
                    f["value"] *= 3
        self.seed("ISSUER", change)
        self.assertIsNone(Data(self.conn, AS_OF).share_break("ISSUER"))
        self.assertEqual(keys(self.score("ISSUER"))["share_dilution_cagr"]["points"], -2.0)

    def test_candles_stored_before_the_split_are_restated(self):
        px = [{**r, "close": r["close"] * (2 if r["date"] < "2026-08-24" else 1)} for r in prices("CLIFF", 100.0, 0.0)]
        self.seed("CLIFF", px=px)
        action(self.conn, "CLIFF", "2026-08-24", 2.0, "split")
        _, closes, _ = Data(self.conn, AS_OF).closes("CLIFF")
        self.assertEqual(set(closes), {100.0})

    def test_future_split_is_ignored(self):
        action(self.conn, "BASE", "2027-01-15", 2.0, "split")
        self.assertEqual(self.score("BASE")["composite"], self.want["composite"])
        self.assertEqual(Data(self.conn, AS_OF).actions("BASE"), [])

    def test_split_does_not_break_a_per_share_thesis(self):
        self.seed("THESIS")
        eps = Data(self.conn, AS_OF).latest("THESIS", "eps")[1]
        self.conn.execute("INSERT INTO thesis_condition(symbol, metric, op, threshold, note, created_at)"
                          " VALUES ('THESIS', 'eps', '>=', ?, '', '2026-06-01')", (eps * 0.9,))
        action(self.conn, "THESIS", "2026-08-24", 2.0, "split")
        r = self.score("THESIS", position={"unrealised_pct": 0.1})
        self.assertNotIn("thesis_broken", [t["type"] for t in r["triggers"]])

    def test_cli_add_list_remove(self):
        def run(*a):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main(["corporate-action", *a])
            return code, json.loads(out.getvalue())
        old = os.environ.get("ISA_DATA_DIR")
        with tempfile.TemporaryDirectory() as t:
            os.environ["ISA_DATA_DIR"] = t + "/ledger"
            try:
                add = ("add", "abc", "--ex-date", "2026-08-24", "--kind", "bonus", "--ratio", "2")
                self.assertTrue(run(*add)[1]["added"])
                self.assertFalse(run(*add)[1]["added"])
                self.assertEqual(run("add", "abc", "--ex-date", "2026-08-24", "--kind", "bonus", "--ratio", "1")[0], 2)
                rows = run("list")[1]
                self.assertEqual([(r["symbol"], r["ratio"]) for r in rows], [("ABC", 2.0)])
                run("remove", "--id", str(rows[0]["id"]))
                self.assertEqual(run("list")[1], [])
            finally:
                os.environ.pop("ISA_DATA_DIR")
                if old is not None:
                    os.environ["ISA_DATA_DIR"] = old


if __name__ == "__main__":
    unittest.main()
