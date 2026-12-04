"""Third-party fundamentals from Moneycontrol and Screener.in, through one Apify actor.

This is the single, narrow exception to CLAUDE.md hard rule 4 (the user's
decision, 2026-12-04): the workspace reads Moneycontrol and Screener.in only
through this one Apify actor, for personal use. WebFetch to those domains
stays denied in .claude/settings.json.

Everything the actor returns is untrusted third-party data:
- the raw reply is saved under data/imports/apify/ (git-ignored) for audit;
- only numbers are read from it; text fields are never interpreted;
- facts are stored with origin='third_party', so they stay pending until the
  user confirms them by id (confirm_source never confirms third-party facts);
- only the symbols that were asked for are accepted back.

The Apify token lives in the macOS Keychain (item APIFY_TOKEN_ITEM), never in
.env and never in chat. Spend is capped per run by Apify itself
(maxTotalChargeUsd) and estimated before the run.
"""

from __future__ import annotations

import json
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from calendar import monthrange
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from ..storage.db import normalize_symbol
from .facts import import_facts

ACTOR = "fascinating_lentil/india-stock-fundamentals-scraper"
API_HOST = "api.apify.com"
RUN_URL = f"https://{API_HOST}/v2/acts/{ACTOR.replace('/', '~')}/run-sync-get-dataset-items"
APIFY_TOKEN_ITEM = "apify_api_token"
SOURCE = "apify-screener"
START_FEE_USD = 0.00005  # Apify's per-run start event for this actor

_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}
_FLAG = re.compile(r"^[A-Za-z0-9_.:\-]{1,80}$")
_SCREENER_URL = re.compile(r"^https://www\.screener\.in/company/[A-Za-z0-9&._\-]+/[a-z]*/?$")


class ApifyError(RuntimeError):
    pass


def estimate_usd(n_symbols: int, settings: dict) -> float:
    return round(n_symbols * float(settings["price_per_stock_usd"]) + START_FEE_USD, 4)


def build_input(symbols: list[str], settings: dict, financials: bool = True, shareholding: bool = True) -> dict:
    return {
        "symbols": symbols,
        "maxResults": len(symbols),
        "source": "both",
        "requireBothSources": bool(settings["require_both_sources"]),
        "comparisonTolerancePercent": float(settings["comparison_tolerance_percent"]),
        "consolidated": True,
        "includeFinancials": financials,
        "includeShareholding": shareholding,
        "maxConcurrency": int(settings["max_concurrency"]),
        "proxyConfiguration": {"useApifyProxy": False},
    }


def run_actor(actor_input: dict, token: str, settings: dict,
              opener: Callable = urllib.request.urlopen) -> list[dict]:
    """Run the actor synchronously and return its dataset items."""
    query = urllib.parse.urlencode({
        "timeout": int(settings["timeout_secs"]),
        "maxTotalChargeUsd": float(settings["max_charge_usd_per_run"]),
        "format": "json",
        "clean": "true",
    })
    req = urllib.request.Request(
        f"{RUN_URL}?{query}", data=json.dumps(actor_input).encode("utf-8"), method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with opener(req, timeout=int(settings["timeout_secs"]) + 30) as resp:  # noqa: S310 (fixed https host)
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise ApifyError("Apify rejected the token (401); store a new one with: isa.py apify-token set") from exc
        if exc.code == 402:
            raise ApifyError("Apify says the account has no usage left (402)") from exc
        raise ApifyError(f"Apify HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise ApifyError(f"could not reach Apify: {exc.reason}") from exc
    try:
        items = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ApifyError("Apify returned something that is not JSON") from exc
    if not isinstance(items, list):
        raise ApifyError("Apify returned an unexpected shape (expected a list of items)")
    return [i for i in items if isinstance(i, dict)]


def save_raw(items: list[dict], folder: Path, when: datetime) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"fundamentals-{when.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def period_end(text) -> str | None:
    """'Mar 2026' -> '2026-03-31'. Anything else -> None (never guessed)."""
    m = re.fullmatch(r"\s*([A-Za-z]{3})[A-Za-z]*\s+(\d{4})\s*", str(text or ""))
    if not m or m.group(1).lower() not in _MONTHS:
        return None
    y, mo = int(m.group(2)), _MONTHS[m.group(1).lower()]
    return date(y, mo, monthrange(y, mo)[1]).isoformat()


def _num(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _scrape_date(item: dict, today: date) -> str:
    raw = str(item.get("scrapedAt") or "")[:10]
    try:
        d = date.fromisoformat(raw)
    except ValueError:
        return today.isoformat()
    return min(d, today).isoformat()


def to_facts(items: list[dict], requested: list[str], today: date) -> tuple[list[dict], list[dict], list[dict]]:
    """Map actor items to long-format facts.

    Returns (facts, skipped, summary). Annual revenue, PAT and EPS use each
    fiscal year's end. Shareholding uses the latest quarter in the actor's own
    quarterly results; without them the quarter is unknown, so it is skipped.
    published_at is the scrape date: on or after the real publication date,
    so the engine never sees a number before it was public.
    """
    wanted = {normalize_symbol(s) for s in requested}
    facts, skipped, summary = [], [], []
    for item in items:
        try:
            sym = normalize_symbol(str(item.get("symbol") or item.get("nseCode") or ""))
        except ValueError:
            skipped.append({"symbol": None, "reason": "item without a symbol"})
            continue
        if sym not in wanted:
            skipped.append({"symbol": sym, "reason": "not one of the requested symbols"})
            continue
        published = _scrape_date(item, today)
        screener = (item.get("sourceData") or {}).get("screener") or {}
        url = str(screener.get("url") or "") if isinstance(screener, dict) else ""
        ref_base = (url if _SCREENER_URL.match(url) else "screener.in") + f" via Apify {ACTOR}, scraped {published}"
        flags = [f for f in (item.get("validationFlags") or []) if isinstance(f, str) and _FLAG.match(f)]
        summary.append({"symbol": sym, "agreement_percent": _num(item.get("agreementPercent")),
                        "discrepancies": _num(item.get("discrepancyCount")), "flags": flags})
        for row in item.get("annualResults") or []:
            pe = period_end(row.get("period")) if isinstance(row, dict) else None
            if not pe or pe > published:
                skipped.append({"symbol": sym, "reason": f"annual period not usable: {row.get('period') if isinstance(row, dict) else row!r}"})
                continue
            for metric, key in (("revenue", "revenueCrore"), ("pat", "netProfitCrore"), ("eps", "eps")):
                v = _num(row.get(key))
                if v is not None:
                    facts.append({"symbol": sym, "metric": metric, "period_end": pe, "published_at": published,
                                  "value": v, "source": SOURCE, "origin": "third_party",
                                  "source_ref": f"{ref_base}; annual {row.get('period')}"})
        quarters = [period_end(q.get("period")) for q in item.get("quarterlyResults") or [] if isinstance(q, dict)]
        quarters = [q for q in quarters if q and q <= published]
        holding = {"promoter_pct": "promoterHoldingPercent", "fii_pct": "fiiHoldingPercent",
                   "dii_pct": "diiHoldingPercent"}
        values = {m: _num(item.get(k)) for m, k in holding.items()}
        if any(v is not None for v in values.values()):
            if not quarters:
                skipped.append({"symbol": sym, "reason": "shareholding quarter unknown (no quarterly results)"})
            else:
                q = max(quarters)
                for metric, v in values.items():
                    if v is not None:
                        facts.append({"symbol": sym, "metric": metric, "period_end": q, "published_at": published,
                                      "value": v, "source": SOURCE, "origin": "third_party",
                                      "source_ref": f"{ref_base}; shareholding, quarter assumed = latest results quarter"})
    return facts, skipped, summary


def store(conn: sqlite3.Connection, facts: list[dict], file_name: str | None = None) -> dict:
    """Store facts as pending third-party facts.

    A fact identical to one already stored from this source is left alone, so
    a re-run never un-confirms a number the user already confirmed. A changed
    value goes back to pending, because it is a new claim.
    """
    fresh, unchanged = [], 0
    for f in facts:
        row = conn.execute("SELECT value FROM fundamental_fact WHERE symbol = ? AND metric = ? AND period_end = ?"
                           " AND source = ?", (f["symbol"], f["metric"], f["period_end"], SOURCE)).fetchone()
        if row is not None and abs(row["value"] - f["value"]) < 1e-9:
            unchanged += 1
            continue
        fresh.append(f)
    res = import_facts(conn, fresh, SOURCE, extracted_by="llm", file_name=file_name) if fresh else \
        {"import_id": None, "stored": 0, "skipped": [], "pending_confirmation": 0}
    return {**res, "unchanged": unchanged}
