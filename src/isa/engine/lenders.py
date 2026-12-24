"""Banks, NBFCs and housing-finance companies.

A lender's borrowings are its raw material, so debt/equity, ROCE, cash conversion
and a free-cash-flow model say nothing about it. Lenders are scored on asset
quality, capital, margins and returns, and valued on return over book value.
"""

from __future__ import annotations

import re
from datetime import date

from .base import BlockResult, Data, Evidence, band, cagr, share_break_text

_INDUSTRY = re.compile(r"\b(banks?|banking|nbfc|lending|lender|housing finance|micro-?finance)\b", re.IGNORECASE)
_NAME = re.compile(r"\b(bank|finance|fincorp|financiers?)\b", re.IGNORECASE)
_FINANCIAL = re.compile(r"financ|bank", re.IGNORECASE)

GROWTH = [(15, 2), (10, 1), (5, 0), (0, -1)]


def is_lender(d: Data, symbol: str) -> bool:
    """From the stored industry, else the name, or because bad-loan figures are stored."""
    r = d.conn.execute("SELECT name, sector, industry FROM security WHERE symbol = ?", (symbol,)).fetchone()
    if r:
        sector = r["sector"] or ""
        if sector and not _FINANCIAL.search(sector):
            return False
        if _INDUSTRY.search(r["industry"] or "") or _NAME.search(r["name"] or ""):
            return True
    return bool(d.latest(symbol, "gnpa_pct"))


def roe_history(d: Data, symbol: str) -> list[tuple[str, float]]:
    """[(period, PAT / average equity)] in percent."""
    eq = [(p, v) for p, v, _ in d.series(symbol, "total_equity")]
    pat = {p: v for p, v, _ in d.series(symbol, "pat")}
    out = []
    for i, (p, now) in enumerate(eq):
        avg = (now + eq[i - 1][1]) / 2 if i else now
        if p in pat and avg > 0:
            out.append((p, pat[p] / avg * 100))
    return out


def _growth(d: Data, symbol: str, metric: str, label: str) -> Evidence | None:
    latest = d.latest(symbol, metric)
    if not latest:
        return None
    blocked = None
    for years in (5, 3):
        old = d.value_years_back(symbol, metric, years)
        if not old:
            continue
        key = f"{metric}_cagr_{years}y"
        if metric == "eps" and not d.comparable(symbol, old[0]):
            blocked = Evidence(key, None, None, f"{label} growth not scored: {share_break_text(d, symbol)}", latest[0])
            continue
        if latest[1] <= 0:
            return Evidence(key, None, -2.0, f"{label} is zero or negative in the latest year", latest[0])
        g = cagr(old[1], latest[1], (date.fromisoformat(latest[0]) - date.fromisoformat(old[0])).days / 365.25)
        if g is None:
            return Evidence(key, None, None, f"{label} turned positive from a loss {years}y ago: growth rate not meaningful", latest[0])
        return Evidence(key, round(g, 2), band(g, GROWTH), f"{label} {years}y CAGR {g:.1f}%", latest[0])
    return blocked


def _low_is_good(value: float, cuts: list[tuple[float, float]]) -> float:
    return next((pts for limit, pts in cuts if value <= limit), -2.0)


def fundamentals(d: Data, symbol: str) -> BlockResult:
    b = BlockResult("fundamentals", expected=11)
    ev = b.evidence
    for metric, label in (("advances", "Loan book"), ("pat", "Profit"), ("eps", "EPS")):
        e = _growth(d, symbol, metric, label)
        if e:
            ev.append(e)
    roe = roe_history(d, symbol)
    if roe:
        p, v = roe[-1]
        ev.append(Evidence("roe", round(v, 2), band(v, [(16, 2), (13, 1), (10, 0), (6, -1)]), f"ROE {v:.1f}%", p))
    for metric, label, cuts in (
            ("roa_pct", "Return on assets", [(1.8, 2), (1.2, 1), (0.8, 0), (0.4, -1)]),
            ("nim_pct", "Net interest margin", [(4, 2), (3, 1), (2.5, 0), (2, -1)]),
            ("car_pct", "Capital adequacy", [(18, 2), (15, 1), (12, 0), (10.5, -1)])):
        x = d.latest(symbol, metric)
        if x:
            ev.append(Evidence(metric, x[1], band(x[1], cuts), f"{label} {x[1]:.1f}%", x[0]))
    for metric, label, cuts in (
            ("gnpa_pct", "Gross bad loans", [(1.5, 2), (3, 1), (5, 0), (8, -1)]),
            ("nnpa_pct", "Net bad loans", [(0.5, 2), (1, 1), (2, 0), (4, -1)]),
            ("cost_to_income_pct", "Cost to income", [(40, 2), (45, 1), (55, 0), (65, -1)])):
        x = d.latest(symbol, metric)
        if x:
            ev.append(Evidence(metric, x[1], _low_is_good(x[1], cuts), f"{label} {x[1]:.1f}%", x[0]))
    now, before = d.latest(symbol, "gnpa_pct"), d.value_years_back(symbol, "gnpa_pct", 1)
    if now and before:
        ch = now[1] - before[1]
        ev.append(Evidence("gnpa_change", round(ch, 2), 1.0 if ch <= -0.5 else -2.0 if ch >= 1.5 else -1.0 if ch >= 0.5 else 0.0,
                           f"Gross bad loans {ch:+.1f} pts since {before[0]}", now[0]))
    return b


def intrinsic_range(d: Data, symbol: str, cfg: dict) -> dict | None:
    """Fair price from return over book: fair P/B = (ROE - growth) / (required return - growth)."""
    eq, sh, roe = d.latest(symbol, "total_equity"), d.latest(symbol, "shares_outstanding"), roe_history(d, symbol)[-3:]
    if not eq or not sh or sh[1] <= 0 or eq[1] <= 0 or len(roe) < 3:
        return None
    book = eq[1] / sh[1]
    r, g = cfg["discount_rate"], cfg["terminal_growth"]
    used = min(sum(v for _, v in roe) / 3 / 100, cfg["lender_max_roe"])
    if used <= g:
        return {"method": "return over book value", "book_per_share": round(book, 2),
                "note": f"average ROE {used:.1%} is not above long-run growth: fair value not meaningful"}

    def fair(k: float) -> float:
        return round(book * (used - g) / max(k - g, 0.01), 2)
    return {"method": "return over book value", "book_per_share": round(book, 2),
            "low": fair(r + 0.01), "base": fair(r), "high": fair(r - 0.01),
            "assumptions": {"roe_used": round(used, 4), "roe_years": [p for p, _ in roe],
                            "discount_rate": r, "growth": g, "max_roe": cfg["lender_max_roe"]}}
