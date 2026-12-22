"""The ledger as plain files: CSV for records, JSON for company facts and analysis.

A ledger is a folder. Opening it loads every file into an in-memory SQLite
database, so the rest of the code keeps using SQL. `commit()` writes back only
the files whose content changed.

    trades.csv, holdings.csv, securities.csv, ...   one row per record
    prices/<SYMBOL>.csv                             daily prices
    facts/<SYMBOL>.json                             company figures and their sources
    analysis/<SYMBOL>.json                          stored labels with evidence, newest first
    audit.jsonl                                     hash-chained log, one event per line

Safety:
- One writer at a time (`.lock`); other commands wait.
- A save is prepared in `.pending/` and then moved into place. If the computer
  stops half-way, the next open finishes the move, so files never disagree.
- Files may be edited by hand. Loading checks columns, numbers, dates, duplicates
  and links between files, and refuses a broken ledger instead of guessing.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import shutil
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote, unquote

FORMAT = 1
MARKER = "ledger.json"
LOCK_WAIT_SECONDS = 60.0

# table -> file, for tables kept in one CSV
SINGLE = {
    "security": "securities.csv",
    "watchlist": "watchlist.csv",
    "import_log": "imports.csv",
    "holding_snapshot": "holdings.csv",
    "trade": "trades.csv",
    "corporate_action": "corporate-actions.csv",
    "thesis_condition": "thesis.csv",
    "research_run": "research-runs.csv",
    "fact_verification": "fact-checks.csv",
    "external_check": "external-checks.csv",
}
PRICES, FACTS, ANALYSIS, AUDIT = "prices", "facts", "analysis", "audit.jsonl"
DAY_COLUMNS = {
    "holding_snapshot": ["as_of"], "trade": ["trade_date"], "price_daily": ["date"],
    "fundamental_fact": ["period_end", "published_at"], "corporate_action": ["ex_date"], "signal": ["as_of"],
}
ORDER = {"security": "symbol", "watchlist": "symbol", "price_daily": "symbol, date"}


class LedgerError(ValueError):
    """The ledger files cannot be used as they are."""


# ---- locks -------------------------------------------------------------------
try:
    import fcntl

    def _try_lock(fh) -> None:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
except ImportError:  # Windows
    import msvcrt

    def _try_lock(fh) -> None:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)


def _lock(path: Path, wait: float):
    fh = open(path, "a+")
    end = time.monotonic() + wait
    while True:
        try:
            _try_lock(fh)
            return fh  # closing the file releases the lock
        except OSError:
            if time.monotonic() >= end:
                fh.close()
                raise LedgerError("another command is still writing to the ledger: wait for it to finish, then "
                                  "run this again") from None
            time.sleep(0.05)


@contextmanager
def _publishing(root: Path):
    fh = _lock(root / ".publish.lock", LOCK_WAIT_SECONDS)
    try:
        yield
    finally:
        fh.close()


# ---- names and values --------------------------------------------------------
def file_name(symbol: str, ext: str) -> str:
    name = quote(symbol, safe=" &-_.")
    if name.startswith("."):
        name = "%2E" + name[1:]
    return name + ext


def _symbol(path: Path) -> str:
    return unquote(path.name[: -len(path.suffix)])


def _columns(conn, table: str) -> list[sqlite3.Row]:
    return conn.execute(f"PRAGMA table_info({table})").fetchall()  # name [1], type [2], notnull [3], default [4]


def _csv(header: list[str], rows) -> bytes:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


# ---- database -> files -------------------------------------------------------
def render(conn: sqlite3.Connection) -> dict[str, bytes]:
    """Every ledger file as it should be now."""
    cur = conn.cursor()
    cur.row_factory = None
    out: dict[str, bytes] = {}
    for table, name in SINGLE.items():
        cols = [c[1] for c in _columns(conn, table)]
        out[name] = _csv(cols, cur.execute(f"SELECT * FROM {table} ORDER BY {ORDER.get(table, 'id')}"))

    def grouped(table: str):
        cols = [c[1] for c in _columns(conn, table) if c[1] != "symbol"]
        order = ORDER.get(table, "symbol, id")
        groups: dict[str, list[tuple]] = {}
        for sym, *row in cur.execute(f"SELECT symbol, {', '.join(cols)} FROM {table} ORDER BY {order}"):
            groups.setdefault(sym, []).append(row)
        return cols, groups

    cols, groups = grouped("price_daily")
    for sym, rows in groups.items():
        out[f"{PRICES}/{file_name(sym, '.csv')}"] = _csv(cols, rows)
    cols, groups = grouped("fundamental_fact")
    for sym, rows in groups.items():
        out[f"{FACTS}/{file_name(sym, '.json')}"] = _records(sym, "facts", [dict(zip(cols, r)) for r in rows])
    cols, groups = grouped("signal")
    for sym, rows in groups.items():
        out[f"{ANALYSIS}/{file_name(sym, '.json')}"] = _records(
            sym, "signals", [_open_payload(dict(zip(cols, r))) for r in reversed(rows)])
    cols = [c[1] for c in _columns(conn, "audit_event")]
    lines = [_json(dict(zip(cols, r))) for r in cur.execute("SELECT * FROM audit_event ORDER BY id")]
    out[AUDIT] = "".join(x + "\n" for x in lines).encode("utf-8")
    return out


def _records(symbol: str, key: str, rows: list[dict]) -> bytes:
    body = ",\n".join("  " + _json(r) for r in rows)
    return f'{{"symbol": {_json(symbol)}, "{key}": [\n{body}\n]}}\n'.encode("utf-8")


def _open_payload(row: dict) -> dict:
    """Show the stored analysis as JSON, not as quoted text, when that loses nothing."""
    raw = row["payload_json"]
    try:
        value = json.loads(raw)
    except ValueError:
        return row
    if json.dumps(value) != raw:
        return row
    del row["payload_json"]
    return {**row, "payload": value}


# ---- files -> database -------------------------------------------------------
def _read_csv(path: Path, name: str) -> tuple[list[str], list[list[str]]]:
    try:
        rows = list(csv.reader(io.StringIO(path.read_text(encoding="utf-8-sig"), newline="")))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise LedgerError(f"{name}: not a readable UTF-8 CSV file ({exc})") from None
    if not rows:
        raise LedgerError(f"{name}: empty file, the header row is missing")
    for i, r in enumerate(rows[1:], 2):
        if r and len(r) != len(rows[0]):
            raise LedgerError(f"{name} row {i}: {len(r)} columns, expected {len(rows[0])}")
    return rows[0], [r for r in rows[1:] if r]


def _insert(conn, table: str, name: str, records: list[dict]) -> None:
    info = {c[1]: c for c in _columns(conn, table)}
    if not records:
        return
    used = list(dict.fromkeys(k for r in records for k in r))
    if unknown := [c for c in used if c not in info]:
        raise LedgerError(f"{name}: unknown column {', '.join(unknown)}")

    def value(col, v):
        if v not in (None, ""):
            return v
        _, _, kind, notnull, default, *_ = info[col]
        if not notnull:
            return None
        if default is not None:
            return default.strip("'")
        return "" if kind == "TEXT" else None

    # rows added by hand may leave the id blank; number them after the others
    if "id" in info:
        records = sorted(records, key=lambda r: r.get("id") in (None, ""))
    sql = f"INSERT INTO {table}({', '.join(used)}) VALUES ({', '.join('?' * len(used))})"
    rows = [[value(c, r.get(c)) for c in used] for r in records]
    try:
        conn.executemany(sql, rows)
    except (sqlite3.Error, OverflowError):
        conn.execute(f"DELETE FROM {table}") if table != "audit_event" else None
        for i, row in enumerate(rows):  # again, one by one, to name the row
            try:
                conn.execute(sql, row)
            except (sqlite3.Error, OverflowError) as exc:
                raise LedgerError(f"{name}: record {i + 1} ({_brief(records[i])}): {exc}") from None
        raise


def _brief(r: dict) -> str:
    return ", ".join(f"{k}={r[k]}" for k in ("id", "symbol", "date", "trade_date", "trade_id", "metric") if r.get(k))


def _validate(conn) -> None:
    where = {**SINGLE, "price_daily": PRICES, "fundamental_fact": FACTS, "signal": ANALYSIS}
    for table, name in where.items():
        cols = _columns(conn, table)
        for c in cols:
            if c[2] in ("REAL", "INTEGER"):
                bad = conn.execute(f"SELECT * FROM {table} WHERE typeof({c[1]}) IN ('text', 'blob') LIMIT 1").fetchone()
                if bad:
                    raise LedgerError(f"{name}: {c[1]} must be a plain number, got {bad[c[1]]!r} ({_brief(dict(bad))})")
        for col in DAY_COLUMNS.get(table, []):
            bad = conn.execute(f"SELECT * FROM {table} WHERE date({col}) IS NOT {col} LIMIT 1").fetchone()
            if bad:
                raise LedgerError(f"{name}: {col} must be YYYY-MM-DD, got {bad[col]!r} ({_brief(dict(bad))})")
        if any(c[1] == "symbol" for c in cols) and conn.execute(
                f"SELECT 1 FROM {table} WHERE symbol IS NULL OR symbol = '' LIMIT 1").fetchone():
            raise LedgerError(f"{name}: a record has no symbol")
    names = {**where, "audit_event": AUDIT}
    for r in conn.execute("PRAGMA foreign_key_check").fetchall():
        row = conn.execute(f"SELECT * FROM {r[0]} WHERE rowid = ?", (r[1],)).fetchone()
        raise LedgerError(f"{names[r[0]]}: refers to a missing record in {names[r[2]]} ({_brief(dict(row))})")


def _load_json(path: Path, name: str, key: str) -> list[dict]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        sym, rows = doc["symbol"], doc[key]
        if sym != _symbol(path):
            raise LedgerError(f"{name}: holds {sym!r}, which does not match the file name")
        return [{"symbol": sym, **r} for r in rows]
    except (ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, LedgerError):
            raise
        raise LedgerError(f"{name}: not a valid ledger file ({exc})") from None


def _load(conn, root: Path) -> None:
    for table, name in SINGLE.items():
        if (root / name).is_file():
            header, rows = _read_csv(root / name, name)
            _insert(conn, table, name, [dict(zip(header, r)) for r in rows])
    for p in sorted((root / PRICES).glob("*.csv")):
        name = f"{PRICES}/{p.name}"
        header, rows = _read_csv(p, name)
        sym = _symbol(p)
        _insert(conn, "price_daily", name, [{"symbol": sym, **dict(zip(header, r))} for r in rows])
    facts = [(f"{FACTS}/{p.name}", _load_json(p, f"{FACTS}/{p.name}", "facts")) for p in sorted((root / FACTS).glob("*.json"))]
    for name, rows in facts:
        _insert(conn, "fundamental_fact", name, rows)
    for p in sorted((root / ANALYSIS).glob("*.json")):
        name = f"{ANALYSIS}/{p.name}"
        rows = _load_json(p, name, "signals")
        for r in rows:
            if "payload" in r:
                r["payload_json"] = json.dumps(r.pop("payload"))
        _insert(conn, "signal", name, rows)
    if (root / AUDIT).is_file():
        events = []
        for i, line in enumerate((root / AUDIT).read_text(encoding="utf-8").split("\n"), 1):
            if line.strip():
                try:
                    events.append(json.loads(line))
                except ValueError:
                    raise LedgerError(f"{AUDIT} line {i}: not valid JSON") from None
        _insert(conn, "audit_event", AUDIT, events)
    _validate(conn)


# ---- saving ------------------------------------------------------------------
def _write(path: Path, data: bytes) -> None:
    with open(path, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def _finish_pending(root: Path) -> None:
    """Move a prepared save into place. Safe to repeat after an interruption."""
    pend = root / ".pending"
    plan = pend / "plan.json"
    if not plan.is_file():
        return
    for step in json.loads(plan.read_text(encoding="utf-8")):
        dst = root / step["file"]
        if step["from"] is None:
            dst.unlink(missing_ok=True)
        elif (src := pend / step["from"]).is_file():
            dst.parent.mkdir(exist_ok=True)
            os.replace(src, dst)
    plan.unlink()


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return st.st_mtime_ns, st.st_size


def _ledger_files(root: Path) -> list[Path]:
    return [p for name in (*SINGLE.values(), AUDIT) if (p := root / name).is_file()] + [
        p for d, ext in ((PRICES, "csv"), (FACTS, "json"), (ANALYSIS, "json")) for p in (root / d).glob("*." + ext)]


def signature(root: Path) -> str:
    """Changes whenever any ledger file changes, by a command or by hand."""
    h = hashlib.sha256()
    for p in sorted(_ledger_files(root)):
        h.update(f"{p.relative_to(root)}{_stamp(p)}".encode())
    return h.hexdigest()


class LedgerConnection(sqlite3.Connection):
    """In-memory database that saves its files on commit."""

    root: Path | None = None
    _writer = None

    def attach_files(self, root: Path, writer) -> None:
        self.root, self._writer = root, writer
        self._remember()
        self._changes = self.total_changes

    def _remember(self) -> None:
        self._known = {p.relative_to(self.root).as_posix(): (hashlib.sha256(p.read_bytes()).digest(), _stamp(p))
                       for p in _ledger_files(self.root)}

    def commit(self) -> None:
        super().commit()
        if self.root is not None and self.total_changes != self._changes:
            self._save()
            self._changes = self.total_changes

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False

    def _save(self) -> None:
        if self._writer is None:
            raise LedgerError("this ledger was opened for reading only")
        root, new = self.root, render(self)
        digests = {name: hashlib.sha256(data).digest() for name, data in new.items()}
        changed = [n for n in new if n not in self._known or self._known[n][0] != digests[n]]
        removed = [n for n in self._known if n not in new]
        if not changed and not removed:
            return
        for n in changed + removed:
            if _stamp(root / n) != (self._known[n][1] if n in self._known else None):
                raise LedgerError(f"{n} was edited while this command was running, so nothing was saved: run it again")
        pend = root / ".pending"
        shutil.rmtree(pend, ignore_errors=True)
        pend.mkdir()
        plan = []
        for i, n in enumerate(changed):
            _write(pend / str(i), new[n])
            plan.append({"file": n, "from": str(i)})
        plan += [{"file": n, "from": None} for n in removed]
        _write(pend / "plan.tmp", json.dumps(plan).encode())
        os.replace(pend / "plan.tmp", pend / "plan.json")
        with _publishing(root):
            _finish_pending(root)
        for n in removed:
            del self._known[n]
        for n in changed:
            self._known[n] = (digests[n], _stamp(root / n))

    def close(self) -> None:
        super().close()
        if self._writer is not None:
            self._writer.close()
            self._writer = None


def _check_marker(root: Path) -> None:
    marker = root / MARKER
    if marker.is_file():
        fmt = json.loads(marker.read_text(encoding="utf-8")).get("format")
        if fmt != FORMAT:
            raise LedgerError(f"{root} uses ledger format {fmt}; this version reads format {FORMAT}")
    elif any(p.name not in (".lock", ".publish.lock", ".DS_Store") for p in root.iterdir()):
        raise LedgerError(f"{root} is not a ledger folder ({MARKER} is missing)")
    else:
        _write(marker, (json.dumps({"format": FORMAT, "note": "Long Ledger data; see docs/DATA_FORMATS.md"}) + "\n").encode())


def open_ledger(root: Path, prepare, read_only: bool = False) -> sqlite3.Connection:
    """Load a ledger folder. `prepare(conn)` creates the empty tables."""
    root.mkdir(parents=True, exist_ok=True)
    writer = None if read_only else _lock(root / ".lock", LOCK_WAIT_SECONDS)
    conn = sqlite3.connect(":memory:", factory=LedgerConnection, check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        prepare(conn)
        with _publishing(root):
            _check_marker(root)
            _finish_pending(root)
            _load(conn, root)
            sqlite3.Connection.commit(conn)
            conn.attach_files(root, writer)
        conn.execute("PRAGMA foreign_keys = ON")
        if read_only:
            conn.execute("PRAGMA query_only = ON")
        return conn
    except BaseException:
        conn.close()
        if writer is not None:
            writer.close()
        raise
