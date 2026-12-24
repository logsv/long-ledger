"""Did the labels work? Replays the engine at past dates and measures what the price did next.

Each date uses only facts published by then (engine.base.Data). The trade is entered at the
next close after the label's date, so the label never sees its own entry price. Labels here
come without position-based sell triggers, because past holdings are not replayed.
"""

from __future__ import annotations

import bisect
import sqlite3
from datetime import date, timedelta
from statistics import mean, median

from ..config import Config
from ..engine import market, scoring
from ..engine.base import Data
from ..tax import add_months

MIN_SAMPLE = 30


def _dates(start: date, last: date, step_months: int) -> list[date]:
    out, i = [], 0
    while (d := add_months(start, i * step_months)) <= last:
        out.append(d)
        i += 1
    return out


def _forward(dates: list[str], closes: list[float], after: date, horizon_days: int) -> tuple[float, str, str] | None:
    """(return, entry date, exit date) from the first close after `after`, held for the horizon."""
    i = bisect.bisect_right(dates, after.isoformat())
    if i >= len(dates) or (date.fromisoformat(dates[i]) - after).days > 10:
        return None
    j = bisect.bisect_left(dates, (date.fromisoformat(dates[i]) + timedelta(days=horizon_days)).isoformat())
    if j >= len(dates) or closes[i] <= 0:
        return None
    return closes[j] / closes[i] - 1, dates[i], dates[j]


def _ranks(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=xs.__getitem__)
    out = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j) / 2
        i = j + 1
    return out


def rank_correlation(xs: list[float], ys: list[float]) -> float | None:
    """Spearman correlation: +1 = higher scores always did better, 0 = no relation."""
    if len(xs) < 3:
        return None
    a, b = _ranks(xs), _ranks(ys)
    ma, mb = mean(a), mean(b)
    va, vb = sum((x - ma) ** 2 for x in a), sum((y - mb) ** 2 for y in b)
    return round(sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (va * vb) ** 0.5, 3) if va and vb else None


def run(conn: sqlite3.Connection, cfg: Config, start: date | None = None, end: date | None = None,
        step_months: int = 3, horizon_days: int = 182) -> dict:
    index = cfg.thresholds["market"]["broad_index"]
    symbols = [r[0] for r in conn.execute(
        "SELECT DISTINCT f.symbol FROM fundamental_fact f JOIN security s ON s.symbol = f.symbol"
        " WHERE s.is_index = 0 AND s.is_etf = 0 ORDER BY f.symbol")]
    first, last = conn.execute("SELECT MIN(date), MAX(date) FROM price_daily WHERE symbol = ?", (index,)).fetchone()
    if not symbols or not first:
        return {"error": f"needs company facts and {index} prices"}
    end = min(end or date.max, date.fromisoformat(last))
    # 200 trading days of index history are needed before the market block means anything
    start = start or date.fromisoformat(first) + timedelta(days=300)
    now = Data(conn, end)  # all prices up to the end date, on one share basis
    rows = []
    days = _dates(start, end - timedelta(days=horizon_days), step_months)
    for day in days:
        bench = _forward(*now.closes(index)[:2], day, horizon_days)
        if not bench:
            continue
        macro, _ = market.evaluate(Data(conn, day), cfg.thresholds, symbols)
        for sym in symbols:
            sig = scoring.evaluate(conn, cfg, sym, day, market_block=macro)
            if sig["composite"] is None:
                continue
            fwd = _forward(*now.closes(sym)[:2], day, horizon_days)
            if not fwd:
                continue
            rows.append({"date": day.isoformat(), "symbol": sym, "label": sig["label"], "composite": sig["composite"],
                         "confidence": sig["confidence"], "return": round(fwd[0], 4),
                         "index_return": round(bench[0], 4), "excess": round(fwd[0] - bench[0], 4)})
    groups = {}
    for label in ("BUY", "ACCUMULATE", "HOLD", "TRIM", "SELL"):
        g = [r for r in rows if r["label"] == label]
        if g:
            groups[label] = {"signals": len(g), "stocks": len({r["symbol"] for r in g}),
                             "mean_return": round(mean(r["return"] for r in g), 4),
                             "median_return": round(median(r["return"] for r in g), 4),
                             "mean_excess": round(mean(r["excess"] for r in g), 4),
                             "beat_index": round(sum(r["excess"] > 0 for r in g) / len(g), 3),
                             "enough_data": len(g) >= MIN_SAMPLE}
    caveats = ["The stocks are the ones you follow today, so past losers you dropped or never held are missing:"
               " results look better than they would have been.",
               "Signals for one stock at nearby dates overlap and are not independent.",
               "Costs, taxes and position-based sell triggers are not included."]
    if len(rows) < MIN_SAMPLE or not any(g["enough_data"] for g in groups.values()):
        caveats.insert(0, f"Too few signals to conclude anything ({len(rows)}).")
    if horizon_days > step_months * 31:
        caveats.append("The horizon is longer than the step, so test periods overlap.")
    return {"engine_version": scoring.ENGINE_VERSION, "index": index, "dates": [d.isoformat() for d in days],
            "horizon_days": horizon_days, "signals": len(rows), "by_label": groups,
            "score_vs_excess_return": rank_correlation([r["composite"] for r in rows], [r["excess"] for r in rows]),
            "caveats": caveats, "rows": rows}
