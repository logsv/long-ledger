import unittest

from fixtures import AS_OF, annual_facts, cfg, db, prices, seed_company
from isa import scorecard
from isa.engine import scoring
from isa.engine.base import Data
from isa.engine.lenders import is_lender
from isa.importers.facts import check_facts
from isa.importers.market import import_securities


def lender_facts(symbol, gnpa=1.2, gnpa_prev=1.4, car=17.0, roe=0.17, **ratios):
    """A lender with no ebitda, debt or cash-flow facts, as /research would store it."""
    keep = {"dividend_per_share", "auditor_qualified", "rpt_pct_revenue", "shares_outstanding"}
    rows = [f for f in annual_facts(symbol, 1000, 0.15, 0.2, 0.0)
            if f["metric"] in keep or f["period_end"][5:] != "03-31" or f["metric"].endswith("_pct")]
    equity = 1000.0
    for i, y in enumerate(range(2021, 2027)):
        pat = equity * roe
        equity += pat * 0.8
        vals = {"revenue": pat * 5, "pat": pat, "eps": pat / 10, "total_equity": equity, "advances": equity * 6,
                "gnpa_pct": gnpa if y == 2026 else gnpa_prev, "nnpa_pct": gnpa / 4, "car_pct": car,
                "nim_pct": ratios.get("nim", 3.8), "roa_pct": ratios.get("roa", 1.9), "cost_to_income_pct": 42.0}
        rows += [{"symbol": symbol, "metric": m, "period_end": f"{y}-03-31", "published_at": f"{y}-05-20",
                  "value": round(v, 4)} for m, v in vals.items()]
    return rows


class LenderTest(unittest.TestCase):
    def setUp(self):
        self.conn = db()

    def seed(self, sym, px=300.0, **kw):
        seed_company(self.conn, sym, "Financial Services", "Retail lending (NBFC)", lender_facts(sym, **kw),
                     prices(sym, px, 0.0))
        return scoring.evaluate(self.conn, cfg(), sym, AS_OF)

    def test_recognised_by_industry_name_or_data(self):
        import_securities(self.conn, [
            {"symbol": "A", "sector": "Financial Services", "industry": "Private sector bank", "name": "A Ltd"},
            {"symbol": "B", "name": "SOMETHING FINANCE"},
            {"symbol": "C", "sector": "Financial Services", "industry": "Stock exchange", "name": "C Ltd"},
            {"symbol": "D", "sector": "Capital Goods", "industry": "Power bank maker", "name": "D Ltd"}])
        d = Data(self.conn, AS_OF)
        self.assertEqual([is_lender(d, s) for s in "ABCD"], [True, True, False, False])

    def test_sound_lender_is_not_punished_for_borrowing(self):
        r = self.seed("SOUND")
        keys = {e["key"] for b in r["blocks"].values() for e in b["evidence"]}
        self.assertFalse(keys & {"debt_to_equity", "roce", "cash_conversion", "ev_ebitda", "fcf_positive_years"})
        self.assertGreaterEqual(r["blocks"]["fundamentals"]["score"], 1.0)
        self.assertEqual(r["blocks"]["fundamentals"]["completeness"], 1.0)
        self.assertIn(r["label"], ("BUY", "ACCUMULATE"))

    def test_bad_loans_and_thin_capital_score_badly(self):
        good, bad = self.seed("GOODL"), self.seed("BADL", gnpa=9.0, gnpa_prev=4.0, car=10.0, roe=0.04, roa=0.3, nim=1.8)
        self.assertLess(bad["blocks"]["fundamentals"]["score"], 0)
        self.assertLess(bad["blocks"]["fundamentals"]["score"], good["blocks"]["fundamentals"]["score"] - 1.5)

    def test_value_rises_with_roe_and_formula(self):
        iv = self.seed("VAL")["blocks"]["valuation"]["extra"]["intrinsic_value"]
        a = iv["assumptions"]
        self.assertAlmostEqual(iv["base"], iv["book_per_share"] * (a["roe_used"] - 0.05) / (0.12 - 0.05), delta=0.5)
        self.assertLess(iv["low"], iv["base"])
        self.assertLess(iv["base"], iv["high"])
        weak = self.seed("LOWROE", roe=0.04)["blocks"]["valuation"]["extra"]["intrinsic_value"]
        self.assertNotIn("base", weak)

    def test_scorecard_uses_lender_groups(self):
        r = self.seed("CARD")
        c = scorecard.build(self.conn, r, AS_OF, [], cfg().valuation)
        shown = [m["key"] for g in c["groups"] for m in g["metrics"]]
        self.assertIn("gnpa", shown)
        self.assertNotIn("debt_to_equity", shown)
        self.assertEqual((c["filled"], c["of"]), (12, 12))

    def test_net_npa_above_gross_is_flagged(self):
        facts = [f for f in lender_facts("ODD") if f["metric"] != "nnpa_pct"]
        facts.append({"symbol": "ODD", "metric": "nnpa_pct", "period_end": "2026-03-31", "published_at": "2026-05-20", "value": 5})
        seed_company(self.conn, "ODD", "Financial Services", "Bank", facts, [])
        self.assertTrue(any("exceeds gross NPA" in i["issue"] for i in check_facts(self.conn, "ODD")))


if __name__ == "__main__":
    unittest.main()
