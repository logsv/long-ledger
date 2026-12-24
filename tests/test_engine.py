import unittest
from datetime import date

from fixtures import AS_OF, annual_facts, cfg, db, prices, seed_bad, seed_company, seed_good
from isa.engine import scoring
from isa.engine.base import Data
from isa.engine.valuation import _history
from isa.importers.facts import import_facts

GOVERNANCE_METRICS = ("promoter_pct", "promoter_pledge_pct", "fii_pct", "dii_pct", "auditor_qualified",
                      "rpt_pct_revenue", "shares_outstanding")


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.cfg = cfg()
        self.conn = db()
        seed_good(self.conn)
        seed_bad(self.conn)

    def test_good_company_is_positive(self):
        r = scoring.evaluate(self.conn, self.cfg, "GOODCO", AS_OF)
        self.assertIn(r["label"], ("BUY", "ACCUMULATE"), r["why"])
        self.assertGreater(r["confidence"], 30)
        self.assertLessEqual(r["confidence"], 70.0)  # Phase 2 blocks missing caps coverage at 0.7
        self.assertTrue(r["why"]["positive"])
        iv = r["blocks"]["valuation"]["extra"]["intrinsic_value"]
        self.assertLess(iv["low"], iv["base"])
        self.assertLess(iv["base"], iv["high"])

    def test_bad_company_vetoed_and_negative(self):
        r = scoring.evaluate(self.conn, self.cfg, "BADCO", AS_OF)
        self.assertNotIn(r["label"], ("BUY", "ACCUMULATE"))
        self.assertIn(r["label"], ("TRIM", "SELL"))
        self.assertTrue(any("pledge" in v for v in r["veto"]))
        self.assertTrue(any("qualified" in v for v in r["veto"]))

    def test_insufficient_data(self):
        r = scoring.evaluate(self.conn, self.cfg, "UNKNOWN", AS_OF)
        self.assertEqual(r["label"], "INSUFFICIENT_DATA")
        self.assertEqual(r["confidence"], 0.0)

    def test_deterministic(self):
        a = scoring.evaluate(self.conn, self.cfg, "GOODCO", AS_OF)
        b = scoring.evaluate(self.conn, self.cfg, "GOODCO", AS_OF)
        self.assertEqual(a["inputs_hash"], b["inputs_hash"])
        self.assertEqual(a["label"], b["label"])

    def test_point_in_time(self):
        # A fact published after as_of must not be used.
        before = scoring.evaluate(self.conn, self.cfg, "GOODCO", date(2026, 5, 1))
        fy26_rev = [e for e in before["blocks"]["fundamentals"]["evidence"] if e["key"].startswith("revenue_cagr")]
        self.assertEqual(fy26_rev[0]["as_of"], "2025-03-31")

    def test_unconfirmed_llm_fact_ignored(self):
        import_facts(self.conn, [{"symbol": "GOODCO", "metric": "auditor_qualified", "period_end": "2026-03-31",
                                  "published_at": "2026-05-21", "value": 1, "source_ref": "ar.pdf p.80"}],
                     source="ar-llm", extracted_by="llm")
        r = scoring.evaluate(self.conn, self.cfg, "GOODCO", AS_OF)
        self.assertFalse(r["veto"])

    def test_thesis_broken_forces_sell(self):
        self.conn.execute("INSERT INTO thesis_condition(symbol, metric, op, threshold, note, created_at)"
                          " VALUES ('GOODCO', 'debt_to_equity', '>=', 5, 'test', '2026-01-01')")
        r = scoring.evaluate(self.conn, self.cfg, "GOODCO", AS_OF, position={"unrealised_pct": 0.1})
        self.assertEqual(r["label"], "SELL")
        self.assertEqual(r["triggers"][0]["type"], "thesis_broken")

    def test_loss_alone_does_not_sell(self):
        r = scoring.evaluate(self.conn, self.cfg, "GOODCO", AS_OF, position={"unrealised_pct": -0.35})
        self.assertIn(r["label"], ("BUY", "ACCUMULATE"))
        self.assertIn("loss_watch", [t["type"] for t in r["triggers"]])

    def test_technicals_never_change_label(self):
        r = scoring.evaluate(self.conn, self.cfg, "GOODCO", AS_OF)
        self.assertNotIn("technicals", r["blocks"])
        self.assertIn("advice", r["technicals"])

    def test_record_audits_signal(self):
        r = scoring.evaluate(self.conn, self.cfg, "GOODCO", AS_OF)
        sid = scoring.record(self.conn, r)
        ev = self.conn.execute("SELECT event_type, payload_json FROM audit_event").fetchall()
        self.assertEqual(ev[-1][0], "signal")
        self.assertIn(str(sid), ev[-1][1])


    def _company(self, symbol, drop=(), **kw):
        facts = [f for f in annual_facts(symbol, 1000, 0.18, 0.20, 0.01, **kw) if f["metric"] not in drop]
        seed_company(self.conn, symbol, "Services", symbol, facts, prices(symbol, 200.0, 0.0))
        return scoring.evaluate(self.conn, self.cfg, symbol, AS_OF)

    @staticmethod
    def _keys(r):
        return {e["key"] for b in r["blocks"].values() for e in b["evidence"]}

    def test_gate_blocks_buy_without_governance(self):
        r = self._company("NOGOV", drop=GOVERNANCE_METRICS)
        self.assertGreaterEqual(r["composite"], self.cfg.weights["labels"]["accumulate"])
        self.assertEqual(r["label"], "HOLD")
        self.assertIsNone(r["timing"])
        self.assertTrue(any("held back to HOLD" in n and "governance" in n for n in r["notes"]), r["notes"])

    def test_gate_blocks_buy_without_valuation(self):
        facts = annual_facts("NOVAL", 1000, 0.18, 0.20, 0.01)
        seed_company(self.conn, "NOVAL", "Services", "NOVAL", facts, [])
        r = scoring.evaluate(self.conn, self.cfg, "NOVAL", AS_OF)
        self.assertGreaterEqual(r["composite"], self.cfg.weights["labels"]["accumulate"])
        self.assertEqual(r["label"], "HOLD")
        self.assertTrue(any(n.endswith("not enough data on valuation") for n in r["notes"]), r["notes"])

    def test_gate_leaves_negative_labels_and_triggers(self):
        facts = [f for f in annual_facts("WEAK", 1000, -0.06, 0.15, -0.015, debt=1500.0)
                 if f["metric"] not in GOVERNANCE_METRICS]
        seed_company(self.conn, "WEAK", "Services", "WEAK", facts, prices("WEAK", 50.0, 0.0006))
        r = scoring.evaluate(self.conn, self.cfg, "WEAK", AS_OF)
        self.assertIn(r["label"], ("TRIM", "SELL"))
        self._company("NOGOV2", drop=GOVERNANCE_METRICS)
        self.conn.execute("INSERT INTO thesis_condition(symbol, metric, op, threshold, note, created_at)"
                          " VALUES ('NOGOV2', 'debt_to_equity', '>=', 5, 'test', '2026-01-01')")
        r = scoring.evaluate(self.conn, self.cfg, "NOGOV2", AS_OF, position={"unrealised_pct": 0.1})
        self.assertEqual(r["label"], "SELL")

    def test_missing_debt_is_unknown_not_zero(self):
        r = self._company("NODEBT", drop=("total_debt",))
        self.assertFalse(self._keys(r) & {"debt_to_equity", "roce", "ev_ebitda", "ev_ebitda_percentile"})
        self.assertIsNone(r["blocks"]["valuation"]["extra"]["multiples"]["ev_ebitda"])
        full = scoring.evaluate(self.conn, self.cfg, "GOODCO", AS_OF)
        self.assertLess(r["blocks"]["fundamentals"]["completeness"], full["blocks"]["fundamentals"]["completeness"])

    def test_stored_zero_debt_is_debt_free(self):
        r = self._company("ZERODEBT", debt=0.0)
        de = [e for e in r["blocks"]["fundamentals"]["evidence"] if e["key"] == "debt_to_equity"]
        self.assertEqual((de[0]["value"], de[0]["points"]), (0.0, 2.0))
        self.assertIn("roce", self._keys(r))

    def test_ev_history_skips_years_without_debt(self):
        facts = [f for f in annual_facts("GAPDEBT", 1000, 0.18, 0.20, 0.01)
                 if not (f["metric"] == "total_debt" and f["period_end"] < "2025-01-01")]
        seed_company(self.conn, "GAPDEBT", "Services", "GAPDEBT", facts, prices("GAPDEBT", 200.0, 0.0))
        hist = _history(Data(self.conn, AS_OF), "GAPDEBT", 10)
        self.assertEqual(len(hist["ev_ebitda"]), 2)
        self.assertGreater(len(hist["pe"]), 2)


    def _iv(self, symbol, **kw):
        return self._company(symbol, **kw)["blocks"]["valuation"]["extra"].get("intrinsic_value")

    def test_net_debt_lowers_intrinsic_value(self):
        light, heavy = self._iv("LIGHT", debt=50.0), self._iv("HEAVY", debt=3000.0)
        self.assertAlmostEqual(light["base"] - heavy["base"], (3000 - 50) / 10.0, delta=0.05)  # 10 crore shares

    def test_debt_above_business_value_scores_worst(self):
        r = self._company("SUNK", debt=60000.0)
        e = [e for e in r["blocks"]["valuation"]["evidence"] if e["key"] == "price_vs_intrinsic"][0]
        self.assertEqual(e["points"], -2.0)
        self.assertNotIn("base", r["blocks"]["valuation"]["extra"]["intrinsic_value"])

    def test_no_range_without_debt(self):
        iv = self._iv("UNKDEBT", drop=("total_debt",))
        self.assertIn("debt is not known", iv["note"])


if __name__ == "__main__":
    unittest.main()
