"""TradingView's public screener through one Apify actor: a cross-check and after-close prices.

Nothing from TradingView becomes a fact or drives a label (CLAUDE.md rule 2).
It is used two ways:

1. Cross-check. TradingView's latest annual revenue and net income are compared
   with the facts already stored. Its "fy" values carry no fiscal-year date, so
   the year is anchored on revenue: the stored fiscal year whose revenue matches
   TradingView's (within tolerance) is the year every metric is compared for.
   If revenue matches none of the two latest stored years, the period is
   reported as unclear, never guessed. (Picking the closest year per metric
   would hide real disagreements behind a neighbouring year's value.) Results
   go to the external_check table for /analyze and /research to show.
2. Prices. Today's daily bar is stored for stocks that have no price for today
   yet (typically watchlist stocks no broker covers), and only after the
   close (`prices_after_ist`) on a weekday. A bar identical to the last stored
   one (an exchange holiday) is skipped.

The raw reply is saved under data/imports/tradingview/ (git-ignored). Only
numbers are read, and only requested symbols are accepted back.
"""

from __future__ import annotations

import sqlite3
import urllib.request
from datetime import datetime, time
from typing import Callable

from ..storage.db import normalize_symbol
from . import apify_client
from .market import import_prices

ACTOR = "scrapix/tradingview-screener"
RUN_URL = apify_client.run_url(ACTOR)
SOURCE = "tradingview"
RUPEES_PER_CRORE = 1e7
CHECKED = {"revenue": "total_revenue_fy", "pat": "net_income_fy"}  # fact metric -> TradingView column (INR)
COLUMNS = ["description", "open", "high", "low", "close", "volume", *CHECKED.values()]


def tv_symbol(symbol: str) -> str:
    """NSE symbol -> 'NSE:SYMBOL'; a numeric BSE code -> 'BSE:500325'."""
    s = normalize_symbol(symbol)
    return f"BSE:{s}" if s.isdigit() else f"NSE:{s}"


def build_input(symbols: list[str]) -> dict:
    return {"markets": ["india"], "symbols": [tv_symbol(s) for s in symbols], "columns": COLUMNS,
            "maxResults": len(symbols), "decimals": 6, "proxyConfiguration": {"useApifyProxy": False}}


def run_actor(actor_input: dict, token: str, settings: dict,
              opener: Callable = urllib.request.urlopen) -> list[dict]:
    return apify_client.run_sync(ACTOR, actor_input, token, int(settings["timeout_secs"]),
                                 float(settings["max_charge_usd_per_run"]), opener=opener)


def _num(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _symbol(item: dict, wanted: set[str]) -> str | None:
    raw = str(item.get("ticker") or str(item.get("symbol") or "").partition(":")[2] or "")
    try:
        sym = normalize_symbol(raw)
    except ValueError:
        return None
    return sym if sym in wanted else None


def diff_pct(a: float, b: float) -> float:
    """Symmetric percentage difference; 0 when both are 0."""
    mean = (abs(a) + abs(b)) / 2
    return 0.0 if mean == 0 else abs(a - b) / mean * 100


def _stored_annual(conn: sqlite3.Connection, symbol: str, metric: str) -> list[tuple[str, float]]:
    """The two latest stored fiscal years for a metric: confirmed values first, then the newest."""
    rows = conn.execute(
        "SELECT period_end, value FROM fundamental_fact WHERE symbol = ? AND metric = ?"
        " ORDER BY period_end DESC, confirmed DESC, published_at DESC", (symbol, metric)).fetchall()
    out: list[tuple[str, float]] = []
    for r in rows:
        if r["period_end"] not in {p for p, _ in out}:
            out.append((r["period_end"], r["value"]))
        if len(out) == 2:
            break
    return out


def cross_check(conn: sqlite3.Connection, items: list[dict], requested: list[str], tolerance_pct: float,
                checked_at: str) -> tuple[list[dict], list[dict]]:
    wanted = {normalize_symbol(s) for s in requested}
    results, skipped = [], []
    for item in items:
        sym = _symbol(item, wanted)
        if sym is None:
            skipped.append({"symbol": item.get("symbol"), "reason": "not one of the requested symbols"})
            continue
        externals = {m: round(v / RUPEES_PER_CRORE, 2) for m, c in CHECKED.items()
                     if (v := _num(item.get(c))) is not None}
        anchor = None  # the stored fiscal year TradingView's "fy" refers to, found from revenue
        if "revenue" in externals:
            fits = [(p, v) for p, v in _stored_annual(conn, sym, "revenue")
                    if diff_pct(v, externals["revenue"]) <= tolerance_pct]
            anchor = fits[0][0] if fits else None
        for metric, external in externals.items():
            stored = dict(_stored_annual(conn, sym, metric))
            if not stored:
                row = {"period_end": None, "stored": None, "diff_pct": None, "status": "no_stored_value"}
            elif anchor is None or anchor not in stored:
                latest = max(stored)
                row = {"period_end": latest, "stored": stored[latest],
                       "diff_pct": round(diff_pct(stored[latest], external), 2), "status": "period_unclear"}
            else:
                d = round(diff_pct(stored[anchor], external), 2)
                row = {"period_end": anchor, "stored": stored[anchor], "diff_pct": d,
                       "status": "match" if d <= tolerance_pct else "mismatch"}
            conn.execute(
                "INSERT INTO external_check(symbol, metric, source, period_end, stored, external, diff_pct, status,"
                " checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(symbol, metric, source) DO UPDATE SET"
                " period_end = excluded.period_end, stored = excluded.stored, external = excluded.external,"
                " diff_pct = excluded.diff_pct, status = excluded.status, checked_at = excluded.checked_at",
                (sym, metric, SOURCE, row["period_end"], row["stored"], external, row["diff_pct"], row["status"],
                 checked_at))
            results.append({"symbol": sym, "metric": metric, "external": external, **row})
    return results, skipped


def fill_prices(conn: sqlite3.Connection, items: list[dict], requested: list[str], now_ist: datetime,
                after: time) -> dict:
    """Store today's bar for stocks with no price today, only after the close on a weekday."""
    wanted = {normalize_symbol(s) for s in requested}
    if now_ist.weekday() >= 5:
        return {"stored": [], "skipped": [{"symbol": None, "reason": "weekend: no new session"}]}
    if now_ist.time() < after:
        return {"stored": [], "skipped": [{"symbol": None,
                                           "reason": f"before {after.strftime('%H:%M')} IST: today's bar is not final"}]}
    today = now_ist.date().isoformat()
    stored, skipped = [], []
    for item in items:
        sym = _symbol(item, wanted)
        close = _num(item.get("close"))
        if sym is None or close is None or close <= 0:
            continue
        if conn.execute("SELECT 1 FROM price_daily WHERE symbol = ? AND date = ?", (sym, today)).fetchone():
            skipped.append({"symbol": sym, "reason": "already has a price for today"})
            continue
        last = conn.execute("SELECT close, volume FROM price_daily WHERE symbol = ? ORDER BY date DESC LIMIT 1",
                            (sym,)).fetchone()
        volume = _num(item.get("volume"))
        if last and abs(last["close"] - close) < 1e-9 and (last["volume"] or 0) == (volume or 0):
            skipped.append({"symbol": sym, "reason": "same bar as the last stored day (exchange holiday?)"})
            continue
        res = import_prices(conn, [{"date": today, "open": _num(item.get("open")), "high": _num(item.get("high")),
                                    "low": _num(item.get("low")), "close": close, "volume": volume}],
                            symbol=sym, source=SOURCE)
        if res["stored"]:
            stored.append(sym)
        else:
            skipped.extend({"symbol": sym, **s} for s in res["skipped"])
    return {"stored": stored, "skipped": skipped}


def latest_checks(conn: sqlite3.Connection, symbol: str | None = None) -> list[dict]:
    q, args = "SELECT symbol, metric, period_end, stored, external, diff_pct, status, checked_at FROM external_check" \
              " WHERE source = ?", [SOURCE]
    if symbol:
        q += " AND symbol = ?"
        args.append(normalize_symbol(symbol))
    return [dict(r) for r in conn.execute(q + " ORDER BY symbol, metric", args)]
