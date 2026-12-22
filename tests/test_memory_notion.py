import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from fixtures import AS_OF, cfg, db, seed_good
from isa import memory, notion_export as nx, service
from isa.importers.broker import import_holdings, import_trades


class MemoryTest(unittest.TestCase):
    def test_entries_items_and_stock_notes(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / "memory"
            memory.add(root, "decision", "Keep data\n in files", day=date(2026, 12, 22))
            memory.add(root, "todo", "first")
            memory.add(root, "todo", "second")
            memory.complete(root, 1)
            memory.add(root, "stock", "watch the new plant", "M&M")
            memory.add(root, "status", "old")
            memory.add(root, "status", "new")
            s = memory.show(root)
            self.assertEqual(s["decisions"], {1: "2026-12-22: Keep data in files"})
            self.assertEqual(len(s["open_items"]), 1)
            self.assertIn("second", s["open_items"][1])
            self.assertEqual(s["stocks_with_notes"], ["M&M"])
            self.assertNotIn("old", s["status"])
            with self.assertRaises(ValueError):
                memory.complete(root, 2)
            with self.assertRaises(ValueError):
                memory.add(root, "stock", "no symbol")


class NotionTest(unittest.TestCase):
    def setUp(self):
        self.conn = db()
        seed_good(self.conn, "AAA")
        # numbers that would be easy to spot if they leaked: 7391 shares at 9173.37, far above the price
        import_holdings(self.conn, [{"symbol": "AAA", "quantity": 7391, "average_price": 9173.37}], "kite",
                        as_of=AS_OF.isoformat())
        import_trades(self.conn, [{"symbol": "AAA", "trade_type": "buy", "quantity": 7391, "price": 9173.37,
                                   "trade_date": "2025-05-01", "trade_id": "1"}], "kite")
        self.conn.execute("INSERT INTO thesis_condition(symbol, metric, op, threshold, note, created_at)"
                          " VALUES ('AAA', 'roce', '>=', 12, 'I hold 7391 shares', '2026-01-01')")
        self.signals = service.run(self.conn, cfg(), AS_OF, record=False)["signals"]
        self.state = nx.load_state(Path("/nonexistent"))

    def test_position_data_is_never_in_the_export(self):
        types = {x["type"] for s in self.signals for x in s["triggers"] + s["flags"]}
        self.assertTrue(types & {"loss_watch", "loss_with_weakening_fundamentals"}, types)
        self.assertIn("loss_from_cost", types)
        out = json.dumps(nx.plan(self.conn, self.signals, self.state), ensure_ascii=False).lower()
        loss = next(s for s in self.signals if s["symbol"] == "AAA")
        pct = next(f["detail"] for f in loss["flags"] if f["type"] == "loss_from_cost").split()[0]
        for secret in ("7391", "7,391", "9173", "9,173", pct, "kite", "average cost", "held", "weight"):
            self.assertNotIn(secret, out)
        self.assertIn("roce >= 12", out)
        self.assertIn("not investment or tax advice", out)

    def test_properties_are_the_allowed_ones(self):
        e = nx.plan(self.conn, self.signals, self.state)["to_send"][0]
        self.assertEqual(tuple(e["properties"]), nx.PROPERTIES)

    def test_only_changed_stocks_are_sent_again(self):
        e = nx.plan(self.conn, self.signals, self.state)["to_send"][0]
        self.assertEqual(e["action"], "create")
        nx.mark_sent(self.state, "AAA", "page-1", e["fingerprint"])
        self.assertEqual(nx.plan(self.conn, self.signals, self.state)["to_send"], [])
        self.signals[0]["label"] = "SELL"
        again = nx.plan(self.conn, self.signals, self.state)["to_send"][0]
        self.assertEqual((again["action"], again["page_id"]), ("update", "page-1"))

    def test_overview_shows_the_present_and_nothing_private(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            memory.add(root, "status", "Data is in files")
            memory.add(root, "decision", "Data lives in a database")
            memory.replace(root, "decision", 1, "Data lives in files")
            memory.add(root, "lesson", "wrong lesson")
            memory.remove(root, "lesson", 1)
            memory.add(root, "todo", "finished")
            memory.add(root, "todo", "still open")
            memory.complete(root, 1)
            memory.add(root, "log", "log line")
            for text in ("Sold 20 shares", "Portfolio is Rs 500", "id ABCDE1234F", "mail a@b.example"):
                memory.add(root, "decision", text)
            memory.add(root, "stock", "private note", "AAA")
            res = nx.overview(root, self.state)
            self.assertEqual(res["content"], "## Where things stand\nData is in files\n\n## To do\n- [ ] still open\n\n"
                                             "## How this project works\n- Data lives in files")
            self.assertEqual((res["changed"], res["held_back_as_private"]), (True, 4))
            self.state["overview_fingerprint"] = res["fingerprint"]
            memory.add(root, "log", "another log line")
            self.assertFalse(nx.overview(root, self.state)["changed"])
            self.assertTrue(nx.save_my_notes(root, "AAA", "check  the plant"))
            self.assertFalse(nx.save_my_notes(root, "AAA", "check the plant"))


if __name__ == "__main__":
    unittest.main()
