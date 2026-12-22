"""One-time move from the old SQLite database to ledger files."""

from __future__ import annotations

import os
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path

from .. import audit
from . import files
from .db import connect


def _rows(conn, table: str) -> list[tuple]:
    return sorted((tuple(r) for r in conn.execute(f"SELECT * FROM {table}")), key=repr)


def migrate_database(old: Path, ledger: Path) -> dict:
    """Write `old` as files next to `ledger`, compare every record, then swap. The old file moves to backups/."""
    if not old.is_file():
        raise FileNotFoundError(f"no database at {old}")
    if ledger.exists() and files._ledger_files(ledger):
        raise ValueError(f"{ledger} already holds data: nothing was changed")
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ledger.parent, prefix=".migrate-") as tmp:
        src = sqlite3.connect(f"{old.resolve().as_uri()}?mode=ro", uri=True)
        copy = sqlite3.connect(Path(tmp) / "copy.db")
        src.backup(copy)
        src.close()
        copy.close()
        db = connect(Path(tmp) / "copy.db")  # brings an older schema up to date, on the copy
        new = Path(tmp) / "ledger"
        connect(new).close()
        for name, data in files.render(db).items():
            (new / name).parent.mkdir(exist_ok=True)
            (new / name).write_bytes(data)
        check = connect(new, read_only=True)
        counts = {}
        try:
            for table in (*files.SINGLE, "price_daily", "fundamental_fact", "signal", "audit_event"):
                a, b = _rows(db, table), _rows(check, table)
                if a != b:
                    raise files.LedgerError(f"{table}: the files do not match the database, so nothing was changed")
                counts[table] = len(a)
            ok, bad = audit.verify(check)
        finally:
            check.close()
            db.close()
        if ledger.exists():  # only locks and the marker: checked above
            for p in ledger.iterdir():
                p.unlink()
            ledger.rmdir()
        os.replace(new, ledger)
    backups = ledger.parent / "backups"
    backups.mkdir(exist_ok=True)
    kept = backups / f"{old.stem}-before-files-{datetime.now():%Y%m%d-%H%M%S}.db"
    os.replace(old, kept)
    return {"ledger": str(ledger), "records": counts, "audit_chain_ok": ok, "first_bad_audit_id": bad,
            "old_database_kept_at": str(kept)}
