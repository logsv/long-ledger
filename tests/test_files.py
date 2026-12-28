"""The ledger as files: round trips, hand edits, locks, interrupted saves and the move from SQLite."""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from fixtures import prices, seed_good
from isa import audit
from isa.importers.broker import import_holdings, import_trades
from isa.importers.market import import_prices
from isa.storage import files
from isa.storage.db import connect
from isa.storage.migrate_files import migrate_database


def dump(conn):
    return {t: sorted(map(repr, (tuple(r) for r in conn.execute(f"SELECT * FROM {t}"))))
            for t in (*files.SINGLE, "price_daily", "fundamental_fact", "signal", "audit_event")}


def fill(conn):
    seed_good(conn, "AAA")
    import_prices(conn, prices("M&M", 100.0, 0.0005), symbol="M&M", source="t")
    import_holdings(conn, [{"symbol": "AAA", "quantity": 10, "average_price": 90.1}], "kite", as_of="2026-11-14")
    import_trades(conn, [{"symbol": "AAA", "trade_type": "buy", "quantity": 10, "price": 90.1,
                          "trade_date": "2026-05-01", "trade_id": "0012345678901234567890"}], "kite")
    conn.execute("UPDATE security SET name = ? WHERE symbol = 'AAA'", ('Aéro, "A"\nLtd',))
    conn.execute("INSERT INTO signal(symbol, as_of, label, confidence, engine_version, inputs_hash, payload_json, created_at)"
                 " VALUES ('AAA', '2026-11-14', 'HOLD', 50, 'x', 'h', ?, 't')", (json.dumps({"why": "₹ é", "n": 0.1}),))
    audit.append(conn, "decision", {"note": "line\u2028separator ₹"}, symbol="AAA")
    conn.commit()


class FilesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.root = self.dir / "ledger"
        conn = connect(self.root)
        fill(conn)
        self.before = dump(conn)
        conn.close()

    def edit(self, name, old, new):
        p = self.root / name
        text = p.read_text(encoding="utf-8")
        self.assertIn(old, text)
        p.write_text(text.replace(old, new, 1), encoding="utf-8")

    def fails(self, words):
        with self.assertRaisesRegex(files.LedgerError, words):
            connect(self.root)

    def test_everything_survives_a_round_trip(self):
        conn = connect(self.root)
        self.assertEqual(dump(conn), self.before)
        self.assertTrue(audit.verify(conn)[0])
        conn.close()
        self.assertTrue((self.root / "prices" / "M&M.csv").is_file())

    def test_uncommitted_changes_are_not_saved(self):
        conn = connect(self.root)
        conn.execute("DELETE FROM trade")
        conn.close()
        conn = connect(self.root)
        self.assertEqual(dump(conn), self.before)
        conn.close()

    def test_a_commit_rewrites_only_changed_files(self):
        stamps = {p: p.stat().st_mtime_ns for p in files._ledger_files(self.root)}
        conn = connect(self.root)
        conn.execute("INSERT INTO watchlist VALUES ('AAA', '2026-11-14', NULL)")
        conn.commit()
        conn.close()
        self.assertEqual([p.name for p, t in stamps.items() if p.stat().st_mtime_ns != t], ["watchlist.csv"])

    def test_removing_the_last_record_removes_the_file(self):
        conn = connect(self.root)
        conn.execute("DELETE FROM price_daily WHERE symbol = 'M&M'")
        conn.commit()
        conn.close()
        self.assertFalse((self.root / "prices" / "M&M.csv").exists())

    def test_row_added_by_hand_without_an_id(self):
        p = self.root / "trades.csv"
        p.write_text(p.read_text() + ",manual,manual,m1,AAA,,SELL,4,120,2026-06-01,\n")
        conn = connect(self.root)
        self.assertEqual(conn.execute("SELECT id, quantity FROM trade WHERE trade_id = 'm1'").fetchone()[1], 4)
        conn.close()

    def test_broken_edits_are_refused_with_the_place(self):
        good = (self.root / "trades.csv").read_text()
        for old, new, words in (("2026-05-01", "01-05-2026", "trade_date must be YYYY-MM-DD"),
                                (",10.0,", ',"1,000",', "quantity must be a plain number"),
                                (",BUY,", ",HOLD,", "trades.csv: record 1"),
                                (",AAA,", ",ZZZ,", "missing record in securities.csv"),
                                ("side,", "direction,", "unknown column direction"),
                                (",BUY,", ",BUY", "row 2: 10 columns")):
            with self.subTest(words):
                self.edit("trades.csv", old, new)
                self.fails(words)
                (self.root / "trades.csv").write_text(good)
        line = good.split("\n")[1]
        (self.root / "trades.csv").write_text(good + "9" + line + "\n")
        self.fails("UNIQUE")

    def test_changed_audit_line_is_detected(self):
        self.edit("audit.jsonl", "separator", "changed")
        conn = connect(self.root)
        self.assertFalse(audit.verify(conn)[0])
        conn.close()

    def test_edit_during_a_command_is_not_overwritten(self):
        conn = connect(self.root)
        conn.execute("UPDATE trade SET quantity = 11")
        self.edit("trades.csv", ",10.0,", ",12.0,")
        with self.assertRaisesRegex(files.LedgerError, "edited while"):
            conn.commit()
        conn.close()
        self.assertIn(",12.0,", (self.root / "trades.csv").read_text())

    def test_second_writer_waits_then_gets_a_clear_error(self):
        first = connect(self.root)
        with mock.patch.object(files, "LOCK_WAIT_SECONDS", 0.2):
            self.fails("another command")
            connect(self.root, read_only=True).close()  # readers are not blocked
        threading.Timer(0.3, first.close).start()
        connect(self.root).close()

    def test_read_only_cannot_write(self):
        conn = connect(self.root, read_only=True)
        with self.assertRaises(Exception):
            conn.execute("DELETE FROM trade")
        conn.close()

    def test_interrupted_save_is_finished_on_the_next_open(self):
        conn = connect(self.root)
        conn.execute("UPDATE trade SET quantity = 11")
        conn.execute("UPDATE holding_snapshot SET quantity = 11")
        real, calls = files.os.replace, []

        def crash(src, dst):
            if Path(dst).parent == self.root:
                calls.append(dst)
                if len(calls) == 2:
                    raise KeyboardInterrupt
            real(src, dst)

        with mock.patch.object(files.os, "replace", crash), self.assertRaises(KeyboardInterrupt):
            conn.commit()
        conn.close()
        conn = connect(self.root, read_only=True)
        self.assertEqual([conn.execute(f"SELECT quantity FROM {t}").fetchone()[0] for t in ("trade", "holding_snapshot")], [11, 11])
        conn.close()

    def test_save_interrupted_before_it_was_ready_changes_nothing(self):
        conn = connect(self.root)
        conn.execute("UPDATE trade SET quantity = 11")
        with mock.patch.object(files.os, "replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            conn.commit()
        conn.close()
        conn = connect(self.root)
        self.assertEqual(dump(conn), self.before)
        conn.close()

    def test_other_folders_are_refused(self):
        other = self.dir / "photos"
        other.mkdir()
        (other / "a.jpg").write_text("x")
        with self.assertRaisesRegex(files.LedgerError, "not a ledger folder"):
            connect(other)

    def test_move_from_sqlite(self):
        old = self.dir / "isa.db"
        conn = connect(old)
        fill(conn)
        before = dump(conn)
        conn.close()
        with self.assertRaisesRegex(ValueError, "already holds data"):
            migrate_database(old, self.root)
        res = migrate_database(old, self.dir / "new" / "ledger")
        self.assertTrue(res["audit_chain_ok"])
        self.assertFalse(old.exists())
        self.assertTrue(Path(res["old_database_kept_at"]).is_file())
        conn = connect(self.dir / "new" / "ledger")
        self.assertEqual(dump(conn), before)
        conn.close()

    def test_old_database_setting(self):
        from isa import config
        with mock.patch.dict(config.os.environ, {"ISA_DB_PATH": "./data/isa.db"}):
            config.os.environ.pop("ISA_DATA_DIR", None)
            self.assertEqual(config.ledger_path(), config.ROOT / "data" / "ledger")
            config.os.environ["ISA_DB_PATH"] = "/elsewhere/mine.db"
            with self.assertRaisesRegex(ValueError, "migrate-files"):
                config.ledger_path()


if __name__ == "__main__":
    unittest.main()
