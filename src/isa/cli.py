"""Command-line interface. Every command prints JSON so Claude can read it.

    python3 tools/isa.py <command> [options]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

from . import audit, service
from .config import ROOT, Config, ledger_path, load_dotenv
from .engine import scoring
from .importers import broker, classification, facts, market
from .importers.common import ImportError_, load_file, load_records, parse_date
from .report import render
from .storage.db import connect, ensure_security, normalize_symbol
from .tax import build_lots, tax_view

OLD_DATABASE = ROOT / "data" / "isa.db"
NO_LEDGER = {"migrate-files", "demo", "apify-token", "memory", "fetch-docs"}
READ_ONLY = {"notion", "backtest", "tax", "sell-check", "cross-check", "audit", "setup-status", "metrics", "coverage",
             "scorecard", "pending-facts", "check-facts", "verify-targets", "research-targets"}
DECISIONS = ("bought", "sold", "trimmed", "added", "held", "ignored", "other")


def _read_input(path: str | None) -> tuple[str, str | None]:
    if path in (None, "-"):
        return sys.stdin.read(), None
    p = Path(path).expanduser()
    return p.read_text(encoding="utf-8-sig"), p.name


def _print(obj) -> None:
    json.dump(obj, sys.stdout, indent=2, default=str, ensure_ascii=False)
    sys.stdout.write("\n")


def _as_of(args) -> date:
    return date.fromisoformat(parse_date(args.as_of)) if getattr(args, "as_of", None) else date.today()


def cmd_init(conn, cfg, args):
    return {"ledger": str(ledger_path()), "schema": "ok"}


def _import(conn, kind, fn, args, **kw):
    if args.file not in (None, "-"):
        p = Path(args.file).expanduser()
        records, name = load_file(p), p.name
    else:
        records, name = load_records(sys.stdin.read()), None
    res = fn(conn, records, file_name=name, **kw)
    audit.append(conn, "import", {"kind": kind, "file": name, **{k: v for k, v in kw.items() if k != "as_of"},
                                  "stored": res["stored"], "skipped": len(res.get("skipped", []))})
    conn.commit()
    return res


def cmd_import_holdings(conn, cfg, args):
    return _import(conn, "holdings", broker.import_holdings, args, source=args.source, as_of=args.as_of)


def cmd_import_trades(conn, cfg, args):
    return _import(conn, "trades", broker.import_trades, args, source=args.source, account=args.account)


def cmd_import_prices(conn, cfg, args):
    return _import(conn, "prices", market.import_prices, args, symbol=args.symbol, source=args.source,
                   is_index=args.index)


def cmd_import_securities(conn, cfg, args):
    return _import(conn, "securities", market.import_securities, args)


def cmd_import_facts(conn, cfg, args):
    return _import(conn, "facts", facts.import_facts, args, source=args.source, extracted_by=args.extracted_by)


def _documents_dir() -> Path:
    return ledger_path().parent / "imports" / "research" / "docs"


def cmd_fetch_docs(conn, cfg, args, opener=None):
    """Download a company's own PDFs and keep only the useful pages as text, for document-reader."""
    from .importers import documents
    specs = json.loads(_read_input(args.file)[0])
    if not isinstance(specs, list) or not specs or not all(isinstance(s, dict) for s in specs):
        raise ValueError('expected a list: [{"id": "AR-FY2026", "url": "https://...", "published_at": "YYYY-MM-DD"}]')
    try:
        return documents.fetch_documents(normalize_symbol(args.symbol), specs, args.site, _documents_dir(),
                                         cfg.thresholds["documents"], tuple(args.host or ()), opener=opener)
    except documents.DocumentError as exc:
        return {"error": str(exc)}


def cmd_import_doc_facts(conn, cfg, args):
    """Store document-reader's CSV rows as pending facts; numbers not printed on the cited page are refused."""
    from .importers import documents
    text, name = _read_input(args.file)
    symbol = normalize_symbol(args.symbol)
    try:
        good, refused = documents.import_rows(symbol, load_records(text), _documents_dir())
    except documents.DocumentError as exc:
        return {"error": str(exc)}
    new, unchanged = [], 0
    for f in good:
        old = conn.execute("SELECT value FROM fundamental_fact WHERE symbol = ? AND metric = ? AND period_end = ?"
                           " AND source = ? AND confirmed = 1",
                           (symbol, f["metric"], f["period_end"], f["source"])).fetchone()
        if old is None:
            new.append(f)
        elif abs(old["value"] - f["value"]) < 1e-9:
            unchanged += 1
        else:  # importing it would silently un-confirm the stored row
            refused.append({"metric": f["metric"], "period_end": f["period_end"],
                            "reason": f"differs from the confirmed {old['value']} from the same document"})
    res = facts.import_facts(conn, new, source="research", extracted_by="llm", file_name=name)
    audit.append(conn, "import", {"kind": "doc_facts", "symbol": symbol, "stored": res["stored"],
                                  "refused": len(refused)})
    conn.commit()
    return {"symbol": symbol, "stored_pending": res["stored"], "already_confirmed": unchanged,
            "refused": refused + res["skipped"], "sources": sorted({f["source"] for f in new})}


def cmd_import_classification(conn, cfg, args):
    text, name = _read_input(args.file)
    records = classification.parse_networth(text)
    mapping = load_records(Path(args.map).expanduser().read_text(encoding="utf-8")) if args.map else None
    res = classification.import_classification(conn, records, mapping, file_name=name)
    audit.append(conn, "import", {"kind": "classification", "file": name, "classified": res["classified"],
                                  "unmatched": len(res["unmatched"])})
    conn.commit()
    return res


def cmd_import_indmoney_tax(conn, cfg, args):
    from .importers import indmoney_tax
    p = Path(args.file).expanduser()
    res = indmoney_tax.import_tax_report(conn, p, file_name=p.name)
    audit.append(conn, "import", {"kind": "indmoney_tax_report", "file": p.name, "sales": res["sales_found"],
                                  "stored": res["stored"], "unknown_isins": len(res["unknown_isins"])})
    conn.commit()
    return res


def cmd_import_5paisa_statement(conn, cfg, args):
    from .importers import fivepaisa_tx
    p = Path(args.file).expanduser()
    name_map = Path(args.name_map).expanduser() if args.name_map else ROOT / "data" / "imports" / "name-map.csv"
    res = fivepaisa_tx.import_statement(conn, p, name_map)
    audit.append(conn, "import", {"kind": "fivepaisa_statement", "file": p.name,
                                  **{k: v for k, v in res.items() if k != "unmatched_names"},
                                  "unmatched": len(res["unmatched_names"])})
    conn.commit()
    return res


def cmd_market(conn, cfg, args):
    run = service.run(conn, cfg, _as_of(args), record=False)
    return run["market"]


def cmd_pending_facts(conn, cfg, args):
    return facts.pending_facts(conn, args.symbol)


def cmd_confirm_facts(conn, cfg, args):
    if args.source:
        res = facts.confirm_source(conn, args.source, require_checks=not args.skip_checks)
        conn.commit()
        return res
    if not args.ids:
        raise ValueError("give fact ids or --source DOCUMENT")
    n = facts.confirm_facts(conn, args.ids)
    conn.commit()
    return {"confirmed": n}


def cmd_check_facts(conn, cfg, args):
    issues = facts.check_facts(conn, args.symbol, args.source)
    return {"issues": issues, "passed": not issues}


def cmd_verify_targets(conn, cfg, args):
    from .importers import verify
    return {"targets": verify.verify_targets(conn, args.symbol),
            "denied_sites": sorted(verify.denied_sites())}


def cmd_verify_facts(conn, cfg, args):
    from .importers import verify
    data = json.loads(Path(args.file).expanduser().read_text(encoding="utf-8"))
    readings = data.get("readings", []) if isinstance(data, dict) else data
    res = verify.apply_verifications(conn, readings, cfg.thresholds["verification"])
    conn.commit()
    return res


BUCKETS = ("new", "incomplete", "stale", "current")


def _parse_range(text: str | None) -> tuple[int, int] | None:
    if not text:
        return None
    a, _, b = text.partition("-")
    lo, hi = int(a), int(b or a)
    if lo < 1 or hi < lo:
        raise ValueError(f"--range must look like 21-40, got {text!r}")
    return lo, hi


def cmd_research_targets(conn, cfg, args):
    """Work queue for /research.

    With queries (symbols or company names): those companies. Without: equity
    holdings by weight, then the watchlist, each with a rank. --only picks
    buckets (new, incomplete, stale, current), --range picks ranks, --top
    limits the count after filtering, --summary returns counts per bucket so
    the user can choose.
    """
    from . import coverage
    from .portfolio import portfolio_view
    from .tax import build_lots
    as_of = _as_of(args)
    rng = _parse_range(args.range)
    only = set(args.only or [])
    if args.refresh:
        only |= {"stale", "current"}
    view = portfolio_view(conn, build_lots(conn, cfg.tax), cfg.thresholds)
    weights = {h["symbol"]: h.get("weight") for h in view["holdings"]}
    out, unresolved = [], []
    if args.queries:
        for q in args.queries:
            r = coverage.resolve(conn, q)
            if r["symbol"] is None and r["match"] in ("ambiguous", "none"):
                unresolved.append(r)  # too vague or several matches: ask the user
                continue
            if r["symbol"] is None:  # a company not yet in the database
                out.append({"symbol": None, "name": r["name"], "isin": None, "weight": None, "match": "new",
                            "rank": None, "data": None, "buckets": ["new"], "reasons": ["not in the database"],
                            "needs": "identify symbol, then full history"})
                continue
            out.append({"symbol": r["symbol"], "name": r["name"], "isin": r["isin"], "match": r["match"], "rank": None})
    else:
        rows = sorted((h for h in view["holdings"] if not h["is_etf"]), key=lambda h: -(h.get("weight") or 0))
        held = {h["symbol"] for h in rows}
        watch = [r[0] for r in conn.execute("SELECT symbol FROM watchlist ORDER BY symbol")]
        for i, sym in enumerate([h["symbol"] for h in rows] + [s for s in watch if s not in held], start=1):
            sec = conn.execute("SELECT name, isin FROM security WHERE symbol = ?", (sym,)).fetchone()
            out.append({"symbol": sym, "name": sec["name"] if sec else None, "isin": sec["isin"] if sec else None,
                        "match": "portfolio" if sym in held else "watchlist", "rank": i})
    targets = []
    for t_ in out:
        if t_["symbol"]:
            st = coverage.status(conn, t_["symbol"])
            b, why = coverage.buckets(st, as_of, args.older_than)
            t_.update(weight=weights.get(t_["symbol"]), data=st, buckets=b, reasons=why,
                      needs="full history" if st["annual_years"] < 3 else
                      "newer report" if "stale" in b else "retry" if "incomplete" in b else "up to date")
        targets.append(t_)
    if rng:
        targets = [t_ for t_ in targets if t_["rank"] and rng[0] <= t_["rank"] <= rng[1]]
    if args.summary:
        summ = {}
        for name in BUCKETS:
            hit = [t_ for t_ in targets if name in t_["buckets"]]
            summ[name] = {"count": len(hit), "weight": round(sum(t_.get("weight") or 0 for t_ in hit), 4),
                          "top": [t_["symbol"] for t_ in hit[:5]]}
        return {"as_of": as_of.isoformat(), "candidates": len(targets), "range": args.range,
                "expected_annual_period": coverage.expected_annual_period(as_of),
                "expected_shareholding_quarter": coverage.expected_shareholding_quarter(as_of),
                "buckets": summ, "unresolved": unresolved}
    if only:
        targets = [t_ for t_ in targets if only & set(t_["buckets"])]
    if not args.queries and args.top:
        targets = targets[: args.top]
    return {"as_of": as_of.isoformat(), "targets": targets, "unresolved": unresolved, "metrics": list(facts.METRICS)}


def cmd_research_log(conn, cfg, args):
    """Record how a /research run went for one stock, or list recent runs."""
    from datetime import datetime
    if args.list:
        q, p = "SELECT symbol, run_at, outcome, facts_stored, site, note FROM research_run", []
        if args.symbol:
            q, p = q + " WHERE symbol = ?", [args.symbol.upper()]
        rows = [dict(r) for r in conn.execute(q + " ORDER BY run_at DESC, id DESC LIMIT ?", (*p, args.limit))]
        return {"runs": rows}
    if not args.symbol or not args.outcome:
        raise ValueError("research-log needs SYMBOL and --outcome (or --list)")
    sym = args.symbol.upper()
    run_at = datetime.now().isoformat(timespec="seconds")
    conn.execute("INSERT INTO research_run(symbol, run_at, outcome, facts_stored, site, note) VALUES (?,?,?,?,?,?)",
                 (sym, run_at, args.outcome, args.facts, args.site, args.note))
    conn.commit()
    return {"logged": {"symbol": sym, "run_at": run_at, "outcome": args.outcome, "facts_stored": args.facts}}


def cmd_coverage(conn, cfg, args):
    from . import coverage
    from .portfolio import portfolio_view
    from .tax import build_lots
    view = portfolio_view(conn, build_lots(conn, cfg.tax), cfg.thresholds)
    rows = [{"symbol": h["symbol"], "weight": h.get("weight"), **coverage.status(conn, h["symbol"])}
            for h in view["holdings"] if not h["is_etf"]]
    covered = [r for r in rows if r["state"] == "full"]
    return {"equity_holdings": len(rows), "with_full_data": len(covered),
            "value_share_covered": round(sum(r["weight"] or 0 for r in covered), 4),
            "holdings": sorted(rows, key=lambda r: -(r["weight"] or 0))}


def cmd_scorecard(conn, cfg, args):
    """Long-investor scorecard per stock: 12 metrics in 4 groups, plus your return per year."""
    syms = [normalize_symbol(x) for x in args.symbols] or None
    run = service.run(conn, cfg, _as_of(args), symbols=syms, record=False)
    cards = run["scorecards"]
    if args.compact:
        return {"as_of": run["as_of"], "stocks": [
            {"symbol": s, "filled": c["filled"], "of": c["of"], "your_return": c["your_return"]["text"],
             **{m["key"]: m["value"] for g in c["groups"] for m in g["metrics"]}}
            for s, c in cards.items()]}
    return {"as_of": run["as_of"], "scorecards": cards}


def cmd_metrics(conn, cfg, args):
    return {k: {"unit": u, "description": d} for k, (u, d) in facts.METRICS.items()}


def cmd_security(conn, cfg, args):
    sym = normalize_symbol(args.symbol)
    ensure_security(conn, sym, name=args.name, isin=args.isin)
    for key in ("sector", "industry"):
        v = getattr(args, key)
        if v:
            conn.execute(f"UPDATE security SET {key} = ? WHERE symbol = ?", (v, sym))
    conn.commit()
    return dict(conn.execute("SELECT * FROM security WHERE symbol = ?", (sym,)).fetchone())


def cmd_watch(conn, cfg, args):
    if args.action == "list":
        return [dict(r) for r in conn.execute("SELECT * FROM watchlist ORDER BY symbol")]
    sym = normalize_symbol(args.symbol)
    if args.action == "add":
        ensure_security(conn, sym)
        conn.execute("INSERT OR REPLACE INTO watchlist(symbol, added_at, note) VALUES (?, ?, ?)",
                     (sym, date.today().isoformat(), args.note))
    else:
        conn.execute("DELETE FROM watchlist WHERE symbol = ?", (sym,))
    audit.append(conn, "watchlist", {"action": args.action, "note": args.note}, symbol=sym)
    conn.commit()
    return {"symbol": sym, "action": args.action}


def cmd_corporate_action(conn, cfg, args):
    """Record splits and bonuses, or list share-count jumps that look like unrecorded ones."""
    if args.action == "list":
        return [dict(r) for r in conn.execute("SELECT * FROM corporate_action ORDER BY symbol, ex_date")]
    if args.action == "suspected":
        from .engine.base import Data
        d = Data(conn, date.today())
        syms = [r[0] for r in conn.execute("SELECT DISTINCT symbol FROM fundamental_fact ORDER BY symbol")]
        return [{"symbol": s, **b} for s in syms if (b := d.share_break(s))]
    if args.action == "remove":
        row = conn.execute("SELECT * FROM corporate_action WHERE id = ?", (args.id,)).fetchone()
        if not row:
            raise ImportError_(f"no corporate action with id {args.id}")
        conn.execute("DELETE FROM corporate_action WHERE id = ?", (args.id,))
        audit.append(conn, "corporate_action", {"action": "remove", **dict(row)}, symbol=row["symbol"])
        conn.commit()
        return {"removed": dict(row)}
    sym, ex = normalize_symbol(args.symbol), date.fromisoformat(args.ex_date).isoformat()
    if args.ratio <= 0 or args.ratio == 1:
        raise ImportError_("--ratio is new shares per old share, for example 2 for a 1:1 bonus")
    ensure_security(conn, sym)
    cur = conn.execute("INSERT OR IGNORE INTO corporate_action(symbol, ex_date, kind, ratio, source, note)"
                       " VALUES (?, ?, ?, ?, 'user', ?)", (sym, ex, args.kind, args.ratio, args.note))
    if cur.rowcount:
        audit.append(conn, "corporate_action", {"action": "add", "ex_date": ex, "kind": args.kind,
                                                "ratio": args.ratio, "note": args.note}, symbol=sym)
    conn.commit()
    return {"symbol": sym, "ex_date": ex, "kind": args.kind, "ratio": args.ratio, "added": bool(cur.rowcount),
            "note": "applies to tax lots bought before this date in every account, and to EPS, dividends and share counts"}


def cmd_thesis(conn, cfg, args):
    if args.action == "list":
        q, a = "SELECT * FROM thesis_condition WHERE active = 1", ()
        if args.symbol:
            q, a = q + " AND symbol = ?", (normalize_symbol(args.symbol),)
        return [dict(r) for r in conn.execute(q + " ORDER BY symbol, id", a)]
    if args.action == "retire":
        conn.execute("UPDATE thesis_condition SET active = 0 WHERE id = ?", (args.id,))
        audit.append(conn, "thesis", {"action": "retire", "id": args.id})
        conn.commit()
        return {"retired": args.id}
    sym = normalize_symbol(args.symbol)
    ensure_security(conn, sym)
    cur = conn.execute(
        "INSERT INTO thesis_condition(symbol, metric, op, threshold, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (sym, args.metric, args.op, args.threshold, args.note, date.today().isoformat()))
    audit.append(conn, "thesis", {"action": "add", "id": cur.lastrowid, "metric": args.metric,
                                  "op": args.op, "threshold": args.threshold, "note": args.note}, symbol=sym)
    conn.commit()
    return {"id": cur.lastrowid, "symbol": sym}


def cmd_analyze(conn, cfg, args):
    sym = normalize_symbol(args.symbol)
    run = service.run(conn, cfg, _as_of(args), symbols=[sym], record=not args.no_record)
    sig = run["signals"][0]
    sig["tax_lots"] = [l for l in run["tax"]["lots"] if l["symbol"] == sym]
    from .importers.tradingview import latest_checks
    sig["external_checks"] = latest_checks(conn, sym)  # display only: never feeds the label
    return sig


def cmd_portfolio(conn, cfg, args):
    run = service.run(conn, cfg, _as_of(args), record=not args.no_record)
    pv = run["portfolio"]
    return {
        "as_of": run["as_of"], "total_value": pv["total_value"], "top5_weight": pv["top5_weight"],
        "breaches": pv["breaches"], "reconciliation": pv["reconciliation"],
        "missing_price": pv["missing_price"], "unclassified": pv["unclassified"],
        "pending_facts": run["pending_facts"],
        "market": {k: run["market"][k] for k in ("regime", "indices", "breadth", "missing")}
                  | {"sector_leaders": run["market"]["sectors"][:3], "sector_laggards": run["market"]["sectors"][-3:]},
        "asset_classes": pv["asset_classes"], "market_caps": pv["market_caps"],
        "unclassified_assets": pv["unclassified_assets"],
        "holdings": [{k: h[k] for k in ("symbol", "quantity", "avg_cost", "price", "value", "weight",
                                        "unrealised_pct", "sector", "asset_class", "market_cap_bucket",
                                        "accounts", "by_account")} for h in pv["holdings"]],
        "signals": [service.summarize(s) for s in run["signals"]],
        "tax_waits": [l for l in run["tax"]["lots"] if l.get("wait_until")],
    }


def _previous_signals(conn, before: str) -> dict[str, dict]:
    """Each symbol's most recent stored signal from before a date (for day-over-day changes)."""
    out = {}
    for sym, payload in conn.execute(
            "SELECT s.symbol, s.payload_json FROM signal s JOIN"
            " (SELECT symbol, MAX(id) mid FROM signal WHERE as_of < ? GROUP BY symbol) m ON s.id = m.mid",
            (before,)):
        try:
            out[sym] = json.loads(payload)
        except (TypeError, ValueError):
            continue
    return out


def cmd_daily(conn, cfg, args):
    """Daily summary: day change, label changes, new flags and triggers, limits, tax dates, open items.

    Records today's signals (like `portfolio`) unless --no-record, then compares with the last
    signals stored before today.
    """
    from . import coverage
    as_of = _as_of(args)
    prev = _previous_signals(conn, as_of.isoformat())
    run = service.run(conn, cfg, as_of, record=not args.no_record)
    pv = run["portfolio"]
    names = run.get("names") or {}
    # day change: quantity x (latest price - previous daily close)
    movers, day_change, prev_value = [], 0.0, 0.0
    for h in pv["holdings"]:
        if not h.get("price") or not h.get("price_date"):
            continue
        r = conn.execute("SELECT close, date FROM price_daily WHERE symbol = ? AND date < ? ORDER BY date DESC LIMIT 1",
                         (h["symbol"], h["price_date"])).fetchone()
        if not r or not r[0]:
            continue
        ch = h["quantity"] * (h["price"] - r[0])
        day_change += ch
        prev_value += h["quantity"] * r[0]
        movers.append({"symbol": h["symbol"], "change": round(ch, 0), "change_pct": round(h["price"] / r[0] - 1, 4),
                       "price": h["price"], "previous_close": r[0], "weight": h.get("weight")})
    movers.sort(key=lambda m: m["change"])
    label_changes, new_flags, new_triggers = [], [], []
    for s in run["signals"]:
        p = prev.get(s["symbol"])
        if p and p.get("label") != s["label"]:
            label_changes.append({"symbol": s["symbol"], "from": p.get("label"), "to": s["label"],
                                  "confidence": s["confidence"], "since": p.get("as_of")})
        old_f = {f["type"] for f in (p or {}).get("flags", [])}
        for f in s.get("flags", []):
            if f["type"] not in old_f and s["held"]:
                new_flags.append({"symbol": s["symbol"], "flag": f["type"], "detail": f["detail"]})
        old_t = {t["type"] for t in (p or {}).get("triggers", [])}
        for t in s.get("triggers", []):
            if t["type"] not in old_t:
                new_triggers.append({"symbol": s["symbol"], "trigger": t["type"], "detail": t["detail"]})
    soon_by: dict[str, dict] = {}
    for l in run["tax"]["lots"]:
        if l.get("days_to_long_term") is None or not 0 < l["days_to_long_term"] <= 30:
            continue
        e = soon_by.setdefault(l["symbol"], {"symbol": l["symbol"], "lots": 0, "quantity": 0.0, "first_long_term": None,
                                             "last_long_term": None, "est_tax_if_sold_now": 0.0})
        e["lots"] += 1
        e["quantity"] += l["quantity"]
        d_ = l.get("long_term_from")
        e["first_long_term"] = min(filter(None, [e["first_long_term"], d_]), default=None)
        e["last_long_term"] = max(filter(None, [e["last_long_term"], d_]), default=None)
        e["est_tax_if_sold_now"] += l.get("est_tax_if_sold") or 0.0
    for e in soon_by.values():
        e["est_tax_if_sold_now"] = round(e["est_tax_if_sold_now"], 0)
    soon = sorted(soon_by.values(), key=lambda e: e["first_long_term"] or "")
    price_dates = sorted({h["price_date"] for h in pv["holdings"] if h.get("price_date")})
    synced = [{"broker": r[0], "holdings_as_of": r[1]} for r in conn.execute(
        "SELECT source, MAX(as_of) FROM holding_snapshot GROUP BY source ORDER BY source")]
    stale_sync = [x["broker"] for x in synced if x["holdings_as_of"] < as_of.isoformat()]
    buckets = {"new": 0, "incomplete": 0, "stale": 0}
    for h in pv["holdings"]:
        if h.get("is_etf"):
            continue
        b, _ = coverage.buckets(coverage.status(conn, h["symbol"]), as_of)
        for k in buckets:
            buckets[k] += k in b
    return {
        "as_of": as_of.isoformat(), "previous_signals_from": max((p.get("as_of") or "" for p in prev.values()), default=None),
        "total_value": round(pv["total_value"], 0),
        "day_change": round(day_change, 0), "day_change_pct": round(day_change / prev_value, 4) if prev_value else None,
        "prices_as_of": price_dates[-1] if price_dates else None,
        "top_gainers": [m for m in reversed(movers[-3:]) if m["change"] > 0],
        "top_losers": [m for m in movers[:3] if m["change"] < 0],
        "regime": run["market"].get("regime"), "market_missing": run["market"].get("missing", []),
        "label_changes": label_changes, "new_flags": new_flags, "new_triggers": new_triggers,
        "breaches": pv["breaches"], "turning_long_term_30d": soon,
        "reconciliation_count": len(pv["reconciliation"]), "missing_price": pv["missing_price"],
        "synced": synced, "not_synced_today": stale_sync,
        "pending_facts": run["pending_facts"], "research": buckets,
        "names": {k: names.get(k) for k in {x["symbol"] for x in label_changes + new_flags + new_triggers}},
    }


def cmd_sell_check(conn, cfg, args):
    """Four sell checks (fundamentals, trend, future, team) with tax if sold now.

    With symbols: those stocks. Without: held stocks worth a review (TRIM/SELL, a sell trigger, or 2+ concerns).
    """
    from . import sellcheck
    as_of = _as_of(args)
    run = service.run(conn, cfg, as_of, record=False)
    if args.symbols:
        want = {normalize_symbol(x) for x in args.symbols}
        checks = [sellcheck.check(conn, cfg, s, as_of, run["tax"]["lots"], run["tax"]["this_year"]) for s in run["signals"] if s["symbol"] in want]
        missing = sorted(want - {c["symbol"] for c in checks})
    else:
        checks, missing = sellcheck.sell_candidates(conn, cfg, run, as_of), []
    if args.history:
        for c in checks:
            c["score_history"] = sellcheck.score_history(conn, c["symbol"], as_of, cfg.thresholds)
    return {"as_of": as_of.isoformat(), "checks": checks, "not_found": missing,
            "ltcg_exemption_remaining": run["tax"]["ltcg_exemption_remaining"]}


def cmd_migrate_files(conn, cfg, args):
    """Copy an old SQLite database into ledger files, check the copy, then set the old file aside."""
    from .storage.migrate_files import migrate_database
    return migrate_database(Path(args.source).expanduser() if args.source else OLD_DATABASE, ledger_path())


def cmd_demo(conn, cfg, args):
    """Build a made-up portfolio in its own database and write its report. Your data is not touched."""
    from . import charts, demo, sellcheck
    path = ROOT / "data" / "demo"
    if ledger_path().resolve() == path.resolve():
        raise ImportError_("ISA_DATA_DIR points at the demo ledger: unset it first")
    c = demo.build(path)
    try:
        run = service.run(c, cfg, date.today(), record=True)
        out = ROOT / "data" / "reports" / "demo.html"
        out.parent.mkdir(parents=True, exist_ok=True)
        as_of = date.fromisoformat(run["as_of"])
        out.write_text(render(run, charts.portfolio_charts(c, run, cfg.thresholds, as_of),
                              sell=charts.sell_review_table(sellcheck.sell_candidates(c, cfg, run, as_of))), encoding="utf-8")
    finally:
        c.close()
    return {"note": "every company, price and trade here is made up", "ledger": str(path), "report": str(out),
            "labels": {s["symbol"]: s["label"] for s in run["signals"]},
            "next": ["python3 tools/dashboard.py --demo",
                     "ISA_DATA_DIR=data/demo python3 tools/isa.py analyze DEMOPUMP"]}


def cmd_memory(conn, cfg, args):
    """Project memory in Markdown files under data/memory/."""
    from . import memory
    root = memory.folder(ledger_path())
    if args.action == "add":
        symbol = normalize_symbol(args.symbol) if args.symbol else None
        text = " ".join(args.text) if args.text else sys.stdin.read()
        return {"saved": str(memory.add(root, args.kind, text, symbol))}
    if args.action == "done":
        return {"done": memory.complete(root, int(args.text[0]))}
    if args.action in ("replace", "remove"):
        symbol = normalize_symbol(args.symbol) if args.symbol else None
        n = int(args.text[0])
        if args.action == "remove":
            return {"removed": memory.remove(root, args.kind, n, symbol)}
        return {"replaced": memory.replace(root, args.kind, n, " ".join(args.text[1:]), symbol)}
    if args.symbol:
        return {"symbol": normalize_symbol(args.symbol), "notes": memory.entries(root, "stock", normalize_symbol(args.symbol))}
    return memory.show(root, args.last)


def cmd_notion(conn, cfg, args):
    """Prepare what /notion-sync sends, and remember what was sent. This command never uses the network."""
    from . import memory, notion_export as nx
    path, root = ledger_path().parent / "notion-state.json", memory.folder(ledger_path())
    state = nx.load_state(path)
    if args.action == "plan":
        run = service.run(conn, cfg, date.today(), record=False)
        symbols = [normalize_symbol(s) for s in args.symbols] or None
        return {"database_url": state["database_url"], "data_source": state["data_source"],
                **nx.plan(conn, run["signals"], state, symbols, args.limit, args.all),
                "overview": nx.overview(root, state)}
    if args.action == "status":
        return {"database_url": state["database_url"], "data_source": state["data_source"],
                "pages": {s: p["page_id"] for s, p in state["pages"].items()}, "overview_sent": bool(state["overview_fingerprint"])}
    body = json.loads(sys.stdin.read())
    if args.action == "sent":
        for k in ("database_url", "data_source", "overview_fingerprint"):
            state[k] = body.get(k) or state[k]
        for p in body.get("pages", []):
            nx.mark_sent(state, normalize_symbol(p["symbol"]), p["page_id"], p["fingerprint"])
        state.pop("memory_sent", None)
        nx.save_state(path, state)
        return {"pages": len(state["pages"]), "overview_sent": bool(state["overview_fingerprint"])}
    return {"new_notes": [s for s, text in body.items() if nx.save_my_notes(root, normalize_symbol(s), text)]}


def cmd_backtest(conn, cfg, args):
    """Replay past labels and compare what followed with the index."""
    from . import backtest
    res = backtest.run(conn, cfg, date.fromisoformat(args.start) if args.start else None,
                       date.fromisoformat(args.end) if args.end else None, args.step_months, args.horizon_days)
    if not args.rows:
        res.pop("rows", None)
    return res


def cmd_tax(conn, cfg, args):
    book = build_lots(conn, cfg.tax)
    from .portfolio import latest_prices
    prices = {k: v[0] for k, v in latest_prices(conn).items()}
    return tax_view(book, prices, _as_of(args), cfg.tax, int(cfg.thresholds["tax_view"]["wait_window_days"]))


def cmd_report(conn, cfg, args):
    run = service.run(conn, cfg, _as_of(args), record=not args.no_record)
    out = Path(args.out).expanduser() if args.out else ROOT / "data" / "reports" / f"portfolio-{run['as_of']}.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    from . import charts, sellcheck
    as_of = date.fromisoformat(run["as_of"])
    out.write_text(render(run, charts.portfolio_charts(conn, run, cfg.thresholds, as_of),
                          sell=charts.sell_review_table(sellcheck.sell_candidates(conn, cfg, run, as_of))),
                   encoding="utf-8")
    return {"report": str(out), "holdings": len(run["portfolio"]["holdings"]), "signals": len(run["signals"])}


def cmd_decision(conn, cfg, args):
    sym = normalize_symbol(args.symbol)
    last = conn.execute("SELECT id, label FROM signal WHERE symbol = ? ORDER BY id DESC LIMIT 1", (sym,)).fetchone()
    eid = audit.append(conn, "decision", {"action": args.action, "note": args.note,
                                          "signal_id": last["id"] if last else None,
                                          "signal_label": last["label"] if last else None}, symbol=sym)
    conn.commit()
    return {"audit_id": eid, "symbol": sym, "action": args.action}


def cmd_audit(conn, cfg, args):
    if args.action == "verify":
        ok, bad = audit.verify(conn)
        return {"ok": ok, "first_bad_id": bad}
    return audit.tail(conn, args.n)


def _fivepaisa_client():
    from .brokers.fivepaisa import FivePaisaClient, Settings
    from .brokers.keychain import SERVICE, Keychain
    return FivePaisaClient(Settings.from_env(), Keychain(os.environ.get("KEYCHAIN_SERVICE") or SERVICE))


FIVEPAISA_SETTINGS = ("FIVEPAISA_USER_KEY", "FIVEPAISA_USER_ID", "FIVEPAISA_CLIENT_CODE")


def _terminal_ask(prompt: str, secret: bool) -> str:
    if secret:
        import getpass
        return getpass.getpass(prompt).strip()
    return input(prompt).strip()


def _fivepaisa_setup(store, ask=None, env_path: Path | None = None) -> dict:
    """Interactive 5paisa setup in the user's own terminal.

    The three Xstream IDs are non-secret settings and go to .env; the encryption
    key is a secret and goes to the Keychain from a hidden prompt. Nothing is
    printed back. Values already set are kept when the user presses Enter.
    """
    from .brokers import fivepaisa as fp
    from .config import set_env_values
    if ask is None:
        if not sys.stdin.isatty():
            return {"error": "run this in your own terminal: python3 tools/isa.py fivepaisa setup "
                             "(it asks for the Xstream IDs and the encryption key at a prompt)"}
        ask = _terminal_ask
    values = {}
    for key in FIVEPAISA_SETTINGS:
        have = bool(os.environ.get(key))
        answer = ask(f"{key} from the 5paisa Xstream dashboard{' (Enter keeps the current value)' if have else ''}: ",
                     False)
        if not answer and not have:
            return {"error": f"{key} is required; nothing was written"}
        values[key] = answer
    has_key = bool(store.get(fp.ENCRYPTION_KEY_ITEM))
    secret = ask(f"5paisa encryption key, input hidden{' (Enter keeps the stored key)' if has_key else ''}: ", True)
    if not secret and not has_key:
        return {"error": "the encryption key is required; nothing was written"}
    written = set_env_values(values, env_path)
    if secret:
        store.set(fp.ENCRYPTION_KEY_ITEM, secret)
    return {"configured": True, "settings_written": written, "encryption_key_in_keychain": True,
            "next": "python3 tools/isa.py fivepaisa login"}


def cmd_fivepaisa(conn, cfg, args, store=None, ask=None):
    from .brokers import fivepaisa as fp
    from .brokers.keychain import KeychainError
    try:
        if args.action == "setup":
            return _fivepaisa_setup(store or _keychain(), ask)
        client = _fivepaisa_client()
        if args.action == "status":
            return {"configured": True, "encryption_key_in_keychain": bool(client.store.get(fp.ENCRYPTION_KEY_ITEM)),
                    "response_url": client.s.response_url, **client.token_status()}
        if args.action == "login":
            if args.no_browser:
                state = "manual"
                return {"open_this_url": client.login_url(state),
                        "then": "after login, copy RequestToken from the address bar and run: "
                                "python3 tools/isa.py fivepaisa token  (paste it on stdin)"}
            res = fp.browser_login(client, timeout=args.timeout)
            audit.append(conn, "import", {"kind": "fivepaisa_login", "client_code": res["client_code"]})
            conn.commit()
            return {"logged_in": True, **res}
        if args.action == "token":
            token = sys.stdin.readline().strip()
            if not token:
                raise ValueError("paste the RequestToken on stdin")
            res = client.exchange_request_token(token)
            return {"logged_in": True, **res}
        if args.action == "logout":
            return {"logged_out": client.logout()}
        if args.action == "trades":  # look at today's rows; stores nothing
            return {"trades": [{k: v for k, v in r.items() if "client" not in k.lower()} for r in client.trade_book()]}
        res = fp.sync(conn, client, prices=not args.no_prices)
        audit.append(conn, "import", {"kind": "fivepaisa_sync", "holdings": res["holdings"],
                                      "trades": res["trades"],
                                      "prices": {k: v for k, v in res["prices"].items() if isinstance(v, int)}})
        conn.commit()
        return res
    except (fp.FivePaisaError, KeychainError) as exc:
        return {"error": str(exc), "session_expired": isinstance(exc, fp.SessionExpired)}


def _keychain():
    from .brokers.keychain import SERVICE, Keychain
    return Keychain(os.environ.get("KEYCHAIN_SERVICE") or SERVICE)


def _addon_off(cfg, name: str) -> dict | None:
    if cfg.thresholds["addons"].get(name):
        return None
    return {"error": f"the {name} add-on is off. To use it, read the note above [addons] in config/thresholds.toml,"
                     f" then set {name} = true under [thresholds.addons] in config/local.toml", "addon": name}


def _apify_settings(cfg) -> dict:
    settings = cfg.thresholds.get("apify_fundamentals")
    if not settings:
        raise ValueError("config/thresholds.toml has no [apify_fundamentals] section")
    return settings


def _universe(conn, cfg) -> list[str]:
    """Equity holdings by weight, then the watchlist (the same order /research uses)."""
    from .portfolio import portfolio_view
    from .tax import build_lots
    view = portfolio_view(conn, build_lots(conn, cfg.tax), cfg.thresholds)
    held = [h["symbol"] for h in sorted((h for h in view["holdings"] if not h["is_etf"]),
                                        key=lambda h: -(h.get("weight") or 0))]
    watch = [r[0] for r in conn.execute("SELECT symbol FROM watchlist ORDER BY symbol")]
    return held + [s for s in watch if s not in held]


def cmd_apify_fundamentals(conn, cfg, args, store=None, opener=None, today=None):
    """Third-party fundamentals (Moneycontrol + Screener.in via one Apify actor), stored pending.

    The narrow exception to CLAUDE.md rule 4. Nothing here is auto-confirmed.
    """
    from datetime import datetime
    from .importers import apify_fundamentals as af
    if off := _addon_off(cfg, "apify_fundamentals"):
        return off
    settings = _apify_settings(cfg)
    symbols = list(dict.fromkeys(normalize_symbol(s) for s in args.symbols)) or _universe(conn, cfg)
    if args.top:
        symbols = symbols[: args.top]
    if not symbols:
        raise ValueError("no symbols: name some, or import holdings / add a watchlist first")
    est, cap = af.estimate_usd(len(symbols), settings), float(settings["max_charge_usd_per_run"])
    plan = {"actor": af.ACTOR, "symbols": symbols, "count": len(symbols), "estimated_usd": est, "cap_usd": cap}
    if est > cap:
        return {"error": f"estimated ${est} is above the per-run cap ${cap}: use --top, or raise "
                         "max_charge_usd_per_run in config/thresholds.toml", **plan}
    if args.dry_run:
        return {"dry_run": True, **plan}
    token = (store or _keychain()).get(af.APIFY_TOKEN_ITEM)
    if not token:
        return {"error": "no Apify token in the Keychain; store it with: python3 tools/isa.py apify-token set", **plan}
    actor_input = af.build_input(symbols, settings, financials=not args.no_financials,
                                 shareholding=not args.no_shareholding)
    try:
        items = af.run_actor(actor_input, token, settings, **({"opener": opener} if opener else {}))
    except af.ApifyError as exc:
        return {"error": str(exc), **plan}
    raw = af.save_raw(items, ledger_path().parent / "imports" / "apify", datetime.now())
    found, skipped, comparison = af.to_facts(items, symbols, today or date.today())
    res = af.store(conn, found, file_name=raw.name)
    audit.append(conn, "import", {"kind": "apify_fundamentals", "file": raw.name, "symbols": len(symbols),
                                  "items": len(items), "stored": res["stored"], "unchanged": res["unchanged"]})
    conn.commit()
    return {**plan, "items": len(items), "raw_file": raw.name, "stored_pending": res["stored"],
            "unchanged": res["unchanged"], "skipped": skipped + res["skipped"],
            "no_data_for": sorted(set(symbols) - {c["symbol"] for c in comparison}), "comparison": comparison,
            "next": "third-party facts: review with `isa.py pending-facts`, confirm by id with `isa.py confirm-facts ID ...`"}


def cmd_setup_status(conn, cfg, args, store=None):
    """What is configured for Apify and 5paisa, as booleans only. Never prints a value.

    `run_in_your_terminal` lists the commands still needed. They prompt for
    secrets themselves, so the user types them in a terminal, never in chat.
    """
    from .brokers import fivepaisa as fp
    from .brokers.keychain import KeychainError
    from .importers.apify_client import APIFY_TOKEN_ITEM
    try:
        store = store or _keychain()
        apify = bool(store.get(APIFY_TOKEN_ITEM))
        enc = bool(store.get(fp.ENCRYPTION_KEY_ITEM))
    except KeychainError as exc:
        return {"error": str(exc)}
    settings = {k: bool(os.environ.get(k)) for k in FIVEPAISA_SETTINGS}
    logged_in = None
    if all(settings.values()) and enc:
        logged_in = fp.FivePaisaClient(fp.Settings.from_env(), store).token_status().get("logged_in", False)
    addons = dict(cfg.thresholds["addons"])
    todo = []
    if any(addons.values()) and not apify:
        todo.append("python3 tools/isa.py apify-token set")
    if not (all(settings.values()) and enc):
        todo.append("python3 tools/isa.py fivepaisa setup")
    elif not logged_in:
        todo.append("python3 tools/isa.py fivepaisa login")
    return {
        "apify": {"token_in_keychain": apify, "used_by": ["apify-fundamentals", "tradingview"]},
        "addons": addons,
        "fivepaisa": {"settings_present": settings, "encryption_key_in_keychain": enc, "logged_in": logged_in},
        "ready": {"apify": apify and addons["apify_fundamentals"], "tradingview": apify and addons["tradingview"],
                  "fivepaisa": bool(logged_in)},
        "run_in_your_terminal": todo,
    }


def cmd_tradingview(conn, cfg, args, store=None, opener=None, now=None):
    """TradingView cross-check of stored revenue and PAT, plus after-close prices. Never a fact or a label."""
    from datetime import datetime, time as _time
    from .brokers.fivepaisa import IST
    from .importers import apify_fundamentals as af
    from .importers import tradingview as tv
    if off := _addon_off(cfg, "tradingview"):
        return off
    settings = cfg.thresholds.get("tradingview")
    if not settings:
        raise ValueError("config/thresholds.toml has no [tradingview] section")
    symbols = list(dict.fromkeys(normalize_symbol(s) for s in args.symbols)) or _universe(conn, cfg)
    if args.top:
        symbols = symbols[: args.top]
    if not symbols:
        raise ValueError("no symbols: name some, or import holdings / add a watchlist first")
    plan = {"actor": tv.ACTOR, "symbols": symbols, "count": len(symbols),
            "cap_usd": float(settings["max_charge_usd_per_run"])}
    if args.dry_run:
        return {"dry_run": True, **plan}
    token = (store or _keychain()).get(tv.apify_client.APIFY_TOKEN_ITEM)
    if not token:
        return {"error": "no Apify token in the Keychain; store it with: python3 tools/isa.py apify-token set", **plan}
    try:
        items = tv.run_actor(tv.build_input(symbols), token, settings, **({"opener": opener} if opener else {}))
    except tv.apify_client.ApifyError as exc:
        return {"error": str(exc), **plan}
    now_ist = (now or datetime.now(IST)).astimezone(IST)
    raw = af.save_raw(items, ledger_path().parent / "imports" / "tradingview", now_ist, prefix="screener")
    checks, skipped = tv.cross_check(conn, items, symbols, float(settings["tolerance_pct"]),
                                     now_ist.isoformat(timespec="seconds"))
    prices = {"stored": [], "skipped": [{"symbol": None, "reason": "--no-prices"}]} if args.no_prices else \
        tv.fill_prices(conn, items, symbols, now_ist, _time.fromisoformat(settings["prices_after_ist"]))
    audit.append(conn, "import", {"kind": "tradingview", "file": raw.name, "symbols": len(symbols),
                                  "items": len(items), "checks": len(checks), "prices": len(prices["stored"])})
    conn.commit()
    return {**plan, "items": len(items), "raw_file": raw.name,
            "mismatches": [c for c in checks if c["status"] == "mismatch"],
            "matches": sum(c["status"] == "match" for c in checks),
            "no_stored_value": sorted({c["symbol"] for c in checks if c["status"] == "no_stored_value"}),
            "prices_stored": prices["stored"], "prices_skipped": prices["skipped"], "skipped": skipped,
            "no_data_for": sorted(set(symbols) - {c["symbol"] for c in checks} - set(prices["stored"])),
            "note": "cross-check only: TradingView figures are never stored as facts and never change a label"}


def cmd_cross_check(conn, cfg, args):
    from .importers import tradingview as tv
    return {"checks": tv.latest_checks(conn, args.symbol)}


def cmd_apify_token(conn, cfg, args, store=None):
    """Keep the Apify API token in the macOS Keychain. It is never printed or written to disk."""
    from .brokers.keychain import KeychainError
    from .importers.apify_fundamentals import APIFY_TOKEN_ITEM
    try:
        store = store or _keychain()
        if args.action == "status":
            return {"token_in_keychain": bool(store.get(APIFY_TOKEN_ITEM))}
        if args.action == "delete":
            return {"deleted": store.delete(APIFY_TOKEN_ITEM)}
        if sys.stdin.isatty():
            import getpass
            token = getpass.getpass("Apify API token (input hidden): ").strip()
        else:
            token = sys.stdin.readline().strip()
        if not token:
            raise ValueError("no token given")
        store.set(APIFY_TOKEN_ITEM, token)
        return {"stored": True, "keychain_item": APIFY_TOKEN_ITEM}
    except KeychainError as exc:
        return {"error": str(exc)}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="isa", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="create the ledger folder")
    s = sub.add_parser("import-holdings", help="broker holdings JSON/CSV (file or stdin)")
    s.add_argument("--source", required=True, choices=broker.SOURCES)
    s.add_argument("--as-of")
    s.add_argument("--file")
    s = sub.add_parser("import-trades", help="broker trades JSON or tradebook CSV")
    s.add_argument("--source", required=True, choices=broker.SOURCES)
    s.add_argument("--account")
    s.add_argument("--file")
    s = sub.add_parser("import-prices", help="daily candles JSON/CSV")
    s.add_argument("--symbol")
    s.add_argument("--source", required=True)
    s.add_argument("--index", action="store_true", help="the symbol is an index, e.g. 'NIFTY 500'")
    s.add_argument("--file")
    s = sub.add_parser("import-securities", help="symbol, isin, name, exchange, sector, industry CSV")
    s.add_argument("--file")
    s = sub.add_parser("import-facts", help="fundamental/shareholding facts (long format)")
    s.add_argument("--source", required=True, help="e.g. screener-export, annual-report-FY26")
    s.add_argument("--extracted-by", choices=facts.EXTRACTED_BY, default="import")
    s.add_argument("--file")
    s = sub.add_parser("fetch-docs", help="download a company's own PDFs and keep only the useful pages, as text")
    s.add_argument("symbol")
    s.add_argument("--site", required=True, help="the company's official domain, e.g. example.com")
    s.add_argument("--host", action="append", help="the company's own file host, if it is on another domain")
    s.add_argument("--file", help='JSON list of {"id", "url", "published_at"[, "file": local PDF]} (default: stdin)')
    s = sub.add_parser("import-doc-facts", help="store document-reader's CSV rows, checked against the cited pages")
    s.add_argument("symbol")
    s.add_argument("--file", help="CSV: metric,period_end,value,doc,page,note (default: stdin)")
    s = sub.add_parser("import-classification", help="INDmoney net-worth/holdings reply: asset class, market cap, ETF")
    s.add_argument("--file")
    s.add_argument("--map", help="JSON/CSV of ind_key -> symbol (or isin) from INDmoney's lookup tool")
    s = sub.add_parser("import-indmoney-tax", help="INDmoney consolidated tax report .xlsx: realised stock/ETF sales")
    s.add_argument("--file", required=True)
    s = sub.add_parser("import-5paisa-statement", help="5paisa EQUITY Transaction .xlsx: splits, transfers, demergers, gap trades")
    s.add_argument("--file", required=True)
    s.add_argument("--name-map", help="CSV company_name,symbol for names that don't match (default data/imports/name-map.csv)")
    s = sub.add_parser("market", help="market regime: index trend, India VIX, breadth, sector rotation")
    s.add_argument("--as-of")
    s = sub.add_parser("pending-facts", help="LLM-extracted facts awaiting confirmation")
    s.add_argument("--symbol")
    s = sub.add_parser("confirm-facts", help="confirm pending facts by id, or a whole document with --source")
    s.add_argument("ids", nargs="*", type=int)
    s.add_argument("--source", help="confirm every pending fact from this document (only if checks pass)")
    s.add_argument("--skip-checks", action="store_true")
    s = sub.add_parser("check-facts", help="consistency checks on stored facts")
    s.add_argument("--symbol")
    s.add_argument("--source")
    s = sub.add_parser("verify-targets", help="pending facts for the fact-verifier agent, without their values")
    s.add_argument("--symbol")
    s = sub.add_parser("verify-facts", help="apply independent second readings; confirms matches from another site")
    s.add_argument("--file", required=True)
    s = sub.add_parser("research-targets", help="work queue for /research (by weight, or given symbols/names)")
    s.add_argument("queries", nargs="*", help="symbols or company names, e.g. DEMOPUMP \"Demo Pumps\"")
    s.add_argument("--top", type=int, default=20, help="at most N targets after filtering (0 = no limit)")
    s.add_argument("--range", help="weight ranks, e.g. 21-40 (portfolio order, then watchlist)")
    s.add_argument("--only", action="append", choices=BUCKETS,
                   help="new | incomplete (failed, partial, pending) | stale (newer report due) | current; repeatable")
    s.add_argument("--older-than", type=int, help="also count data imported more than N days ago as stale")
    s.add_argument("--summary", action="store_true", help="counts per bucket, to choose what to research")
    s.add_argument("--refresh", action="store_true", help="only stocks that already have data (= --only stale --only current)")
    s.add_argument("--as-of")
    s = sub.add_parser("research-log", help="record or list /research outcomes per stock")
    s.add_argument("symbol", nargs="?")
    s.add_argument("--outcome", choices=["ok", "partial", "failed"])
    s.add_argument("--facts", type=int, default=0, help="facts stored in this run")
    s.add_argument("--site", help="official site used")
    s.add_argument("--note", help="why it failed or what is missing")
    s.add_argument("--list", action="store_true")
    s.add_argument("--limit", type=int, default=50)
    s = sub.add_parser("scorecard", help="long-investor scorecard: valuation, quality, growth, safety, your return/yr")
    s.add_argument("symbols", nargs="*")
    s.add_argument("--compact", action="store_true", help="one flat row per stock")
    s.add_argument("--as-of")
    s = sub.add_parser("coverage", help="company-data coverage per holding")
    sub.add_parser("metrics", help="list accepted fact metrics")
    s = sub.add_parser("security", help="set sector/industry/name for a stock")
    s.add_argument("symbol")
    s.add_argument("--sector")
    s.add_argument("--industry")
    s.add_argument("--name")
    s.add_argument("--isin")
    s = sub.add_parser("watch")
    s.add_argument("action", choices=("add", "remove", "list"))
    s.add_argument("symbol", nargs="?")
    s.add_argument("--note")
    s = sub.add_parser("memory", help="project memory in Markdown: show, add, replace or remove an entry, tick an open item")
    s.add_argument("action", choices=("show", "add", "replace", "remove", "done"))
    s.add_argument("text", nargs="*", help="add: the entry (or stdin); replace: number and new text; remove, done: the number")
    s.add_argument("--kind", choices=("status", "decision", "todo", "lesson", "log", "stock"), default="log")
    s.add_argument("--symbol", help="for stock notes")
    s.add_argument("--last", type=int, default=10)
    s = sub.add_parser("notion", help="for /notion-sync: plan what to send (analysis only), and record what was sent")
    s.add_argument("action", choices=("plan", "sent", "notes", "status"))
    s.add_argument("symbols", nargs="*")
    s.add_argument("--limit", type=int, default=0, help="at most N stocks")
    s.add_argument("--all", action="store_true", help="include unchanged stocks")
    s = sub.add_parser("migrate-files", help="move an old SQLite database (data/isa.db) into ledger files, with checks")
    s.add_argument("--from", dest="source", help="the old .db file (default: data/isa.db)")
    sub.add_parser("demo", help="made-up portfolio in data/demo with a report, to try the tool")
    s = sub.add_parser("backtest", help="replay past labels and compare the returns that followed with the index")
    s.add_argument("--start", help="first label date, YYYY-MM-DD (default: 300 days into the index history)")
    s.add_argument("--end", help="last price date to use")
    s.add_argument("--step-months", type=int, default=3)
    s.add_argument("--horizon-days", type=int, default=182)
    s.add_argument("--rows", action="store_true", help="include every signal")
    s = sub.add_parser("corporate-action", help="splits and bonuses: add, list, remove, or list suspected unrecorded ones")
    s.add_argument("action", choices=("add", "list", "remove", "suspected"))
    s.add_argument("symbol", nargs="?")
    s.add_argument("--ex-date", help="YYYY-MM-DD")
    s.add_argument("--kind", choices=("split", "bonus"))
    s.add_argument("--ratio", type=float, help="new shares per old share: 2 for a 1:1 bonus or a face value 10 to 5 split")
    s.add_argument("--note", help="where you read it, e.g. the company notice URL")
    s.add_argument("--id", type=int, help="for remove")
    s = sub.add_parser("thesis")
    s.add_argument("action", choices=("add", "list", "retire"))
    s.add_argument("symbol", nargs="?")
    s.add_argument("metric", nargs="?")
    s.add_argument("op", nargs="?", choices=(">", ">=", "<", "<="))
    s.add_argument("threshold", nargs="?", type=float)
    s.add_argument("--note")
    s.add_argument("--id", type=int)
    for name in ("analyze", "portfolio", "report"):
        s = sub.add_parser(name)
        if name == "analyze":
            s.add_argument("symbol")
        if name == "report":
            s.add_argument("--out")
        s.add_argument("--as-of")
        s.add_argument("--no-record", action="store_true", help="do not store signals")
    s = sub.add_parser("daily", help="daily summary: day change, label changes, new flags, limits, tax dates")
    s.add_argument("--as-of")
    s.add_argument("--no-record", action="store_true", help="do not store today's signals")
    s = sub.add_parser("sell-check", help="four sell checks per stock: fundamentals, trend, future (thesis), team")
    s.add_argument("symbols", nargs="*")
    s.add_argument("--history", action="store_true", help="add fundamentals/governance score history (12 quarters)")
    s.add_argument("--as-of")
    s = sub.add_parser("tax")
    s.add_argument("--as-of")
    s = sub.add_parser("decision", help="record what you decided or did")
    s.add_argument("symbol")
    s.add_argument("action", choices=DECISIONS)
    s.add_argument("--note")
    s = sub.add_parser("fivepaisa", help="5paisa read-only API: setup (in your terminal), status, login, token, trades, sync, logout")
    s.add_argument("action", choices=("setup", "status", "login", "token", "trades", "sync", "logout"))
    s.add_argument("--no-browser", action="store_true", help="print the login URL instead of opening it")
    s.add_argument("--timeout", type=int, default=300, help="seconds to wait for the login redirect")
    s.add_argument("--no-prices", action="store_true", help="skip daily price download")
    s = sub.add_parser("apify-fundamentals",
                       help="third-party fundamentals (Moneycontrol + Screener.in via one Apify actor), stored pending")
    s.add_argument("symbols", nargs="*", help="NSE symbols or BSE codes (default: equity holdings by weight, then watchlist)")
    s.add_argument("--top", type=int, default=0, help="only the first N symbols")
    s.add_argument("--dry-run", action="store_true", help="show the symbols and estimated cost; call nothing")
    s.add_argument("--no-financials", action="store_true", help="skip annual results (revenue, PAT, EPS)")
    s.add_argument("--no-shareholding", action="store_true", help="skip promoter/FII/DII holdings")
    s = sub.add_parser("apify-token", help="Apify API token in the macOS Keychain: set (hidden prompt or stdin), status, delete")
    s.add_argument("action", choices=("set", "status", "delete"))
    sub.add_parser("setup-status", help="what is configured for Apify and 5paisa (booleans only) and which setup commands remain")
    s = sub.add_parser("tradingview",
                       help="TradingView cross-check of stored revenue/PAT, plus after-close prices (never facts or labels)")
    s.add_argument("symbols", nargs="*", help="NSE symbols or BSE codes (default: equity holdings by weight, then watchlist)")
    s.add_argument("--top", type=int, default=0, help="only the first N symbols")
    s.add_argument("--dry-run", action="store_true", help="show the symbols; call nothing")
    s.add_argument("--no-prices", action="store_true", help="cross-check only; store no prices")
    s = sub.add_parser("cross-check", help="latest TradingView cross-check results (match, mismatch, no stored value)")
    s.add_argument("symbol", nargs="?")
    s = sub.add_parser("audit")
    s.add_argument("action", choices=("tail", "verify"))
    s.add_argument("-n", type=int, default=20)
    return p


def _validate(args, p: argparse.ArgumentParser) -> None:
    if args.cmd == "watch" and args.action in ("add", "remove") and not args.symbol:
        p.error("watch add/remove needs a symbol")
    if args.cmd == "backtest" and (args.step_months < 1 or args.horizon_days < 1):
        p.error("backtest: --step-months and --horizon-days must be at least 1")
    if args.cmd == "corporate-action":
        if args.action == "add" and None in (args.symbol, args.ex_date, args.kind, args.ratio):
            p.error("corporate-action add SYMBOL --ex-date YYYY-MM-DD --kind split|bonus --ratio N")
        if args.action == "remove" and args.id is None:
            p.error("corporate-action remove --id N")
    if args.cmd == "memory" and args.action in ("done", "replace", "remove") and not (args.text and args.text[0].isdigit()):
        p.error(f"memory {args.action} N")
    if args.cmd == "thesis":
        if args.action == "add" and None in (args.symbol, args.metric, args.op, args.threshold):
            p.error("thesis add SYMBOL METRIC OP THRESHOLD")
        if args.action == "retire" and args.id is None:
            p.error("thesis retire --id N")


def main(argv: list[str] | None = None) -> int:
    p = build_parser()
    args = p.parse_args(argv)
    _validate(args, p)
    load_dotenv()
    try:
        cfg = Config.load()
    except ValueError as exc:  # includes TOML syntax errors
        _print({"error": f"settings: {exc}"})
        return 2
    conn = None
    try:
        if args.cmd not in NO_LEDGER:
            path = ledger_path()
            if OLD_DATABASE.is_file() and path == ROOT / "data" / "ledger" and not path.exists():
                raise ValueError("your data is still in data/isa.db: run `python3 tools/isa.py migrate-files` once")
            conn = connect(path, read_only=args.cmd in READ_ONLY)
        handler = globals()["cmd_" + args.cmd.replace("-", "_")]
        result = handler(conn, cfg, args)
        _print(result)
        return 2 if isinstance(result, dict) and "error" in result else 0
    except (ImportError_, ValueError, json.JSONDecodeError, FileNotFoundError) as exc:
        _print({"error": str(exc)})
        return 2
    finally:
        if conn is not None:
            conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
