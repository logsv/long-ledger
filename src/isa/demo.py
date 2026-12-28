"""A made-up portfolio, so you can try the reports without connecting a broker.

Every company, price and trade is invented. The demo lives in its own folder
(data/demo) and never touches your data.
"""

from __future__ import annotations

import random
import shutil
import sqlite3
from datetime import date, timedelta
from pathlib import Path

from .importers.broker import import_holdings, import_trades
from .importers.facts import import_facts
from .importers.market import import_prices, import_securities
from .storage.db import connect
from .storage.files import MARKER

# symbol, name, sector, industry, price today, yearly drift, revenue growth, margin, margin step, debt, pledge
COMPANIES = [
    ("DEMOPUMP", "Demo Pumps Ltd", "Capital Goods", "Industrial pumps", 420, 0.22, 0.19, 0.19, 0.008, 40, 0),
    ("DEMOSOFT", "Demo Software Ltd", "Information Technology", "Enterprise software", 1250, 0.10, 0.12, 0.26, 0.002, 0, 0),
    ("DEMOCHEM", "Demo Chemicals Ltd", "Chemicals", "Specialty chemicals", 310, -0.14, 0.03, 0.18, -0.012, 900, 0),
    ("DEMOTEX", "Demo Textiles Ltd", "Textiles", "Yarn and fabric", 85, -0.28, -0.05, 0.13, -0.014, 1500, 32),
    ("DEMOPHRM", "Demo Pharma Ltd", "Healthcare", "Finished dosages", 760, 0.16, 0.15, 0.22, 0.004, 120, 0),
    ("DEMOFOOD", "Demo Foods Ltd", "FMCG", "Packaged foods", 540, 0.05, 0.09, 0.17, 0.001, 60, 0),
]
LENDER = ("DEMOBANK", "Demo Finance Ltd", "Financial Services", "Retail lending (NBFC)", 690, 0.13)
INDICES = [("NIFTY 500", 23000, 0.11), ("NIFTY 50", 25500, 0.10), ("INDIA VIX", 14, 0.0)]


def _walk(rng: random.Random, today: date, end: float, drift: float, years: int = 6, vol: float = 0.011) -> list[dict]:
    """Weekday closes that finish at `end`."""
    days = [d for i in range(years * 365, -1, -1) if (d := today - timedelta(days=i)).weekday() < 5]
    px, out = end, []
    for d in reversed(days):
        out.append({"date": d.isoformat(), "close": round(px, 2), "volume": rng.randint(80_000, 160_000)})
        px /= 1 + drift / 252 + rng.gauss(0, vol)
    return out[::-1]


def _annual(sym: str, years: list[int], values) -> list[dict]:
    return [{"symbol": sym, "metric": m, "period_end": f"{y}-03-31", "published_at": f"{y}-05-20", "value": round(v, 4)}
            for i, y in enumerate(years) for m, v in values(i).items()]


def build(path: Path, today: date | None = None) -> sqlite3.Connection:
    """Create the demo ledger from scratch at `path`."""
    today = today or date.today()
    rng = random.Random(7)
    path.parent.mkdir(parents=True, exist_ok=True)
    if (path / MARKER).is_file():
        shutil.rmtree(path)
    conn = connect(path)
    for name, level, drift in INDICES:
        import_prices(conn, _walk(rng, today, level, drift, vol=0.02 if "VIX" in name else 0.007), name, "demo", is_index=True)
    last_fy = today.year if today >= date(today.year, 5, 20) else today.year - 1
    years = list(range(last_fy - 5, last_fy + 1))
    quarters = [q for y in (today.year - 2, today.year - 1, today.year) for q in (f"{y}-03-31", f"{y}-06-30", f"{y}-09-30", f"{y}-12-31")
                if date.fromisoformat(q) + timedelta(days=21) <= today][-6:]
    holdings, facts = [], []
    everyone = [c[:6] for c in COMPANIES] + [LENDER]
    import_securities(conn, [{"symbol": s, "name": n, "sector": sec, "industry": ind} for s, n, sec, ind, *_ in everyone])
    closes = {}
    for s, _, _, _, price, drift in everyone:
        rows = _walk(rng, today, price, drift)
        closes[s] = {r["date"]: r["close"] for r in rows}
        import_prices(conn, rows, s, "demo")
    for s, _, _, _, price, _, growth, margin, step, debt, pledge in COMPANIES:
        shares, equity = 12.0, 900.0

        def year(i, shares=shares):
            nonlocal equity
            rev = price * 4 * (1 + growth) ** (i - 5)
            ebitda = rev * (margin + step * i)
            interest = debt * 0.09
            pat = max(ebitda * 0.85 - interest, -200) * 0.75
            equity += pat * 0.7
            return {"revenue": rev, "ebitda": ebitda, "ebit": ebitda * 0.85, "pat": pat, "eps": pat / shares,
                    "total_equity": equity, "total_debt": debt, "cash": 70, "interest_expense": interest,
                    "cfo": pat * (1.05 if step > 0 else 0.6) + 5, "capex": abs(pat) * 0.35, "shares_outstanding": shares,
                    "dividend_per_share": max(pat, 0) / shares * 0.25, "auditor_qualified": 0, "rpt_pct_revenue": 1.5}
        facts += _annual(s, years, year)
    book = 5200.0

    def lender_year(i):
        nonlocal book
        pat = book * 0.165
        book += pat * 0.85
        return {"revenue": pat * 5, "pat": pat, "eps": pat / 14, "total_equity": book, "shares_outstanding": 14.0,
                "advances": book * 5.5, "gnpa_pct": 2.9 - 0.25 * i, "nnpa_pct": 0.9 - 0.08 * i, "car_pct": 18.4,
                "nim_pct": 4.4, "roa_pct": 2.1, "cost_to_income_pct": 41.0, "dividend_per_share": pat / 14 * 0.15,
                "auditor_qualified": 0, "rpt_pct_revenue": 0.5}
    facts += _annual(LENDER[0], years, lender_year)
    for s, pledge in [(c[0], c[10]) for c in COMPANIES] + [(LENDER[0], 0)]:
        for i, q in enumerate(quarters):
            pub = (date.fromisoformat(q) + timedelta(days=21)).isoformat()
            for m, v in (("promoter_pct", 54 + 0.1 * i), ("promoter_pledge_pct", pledge), ("fii_pct", 16 + 0.4 * i),
                         ("dii_pct", 11 + 0.3 * i), ("mf_pct", 7)):
                facts.append({"symbol": s, "metric": m, "period_end": q, "published_at": pub, "value": v})
    res = import_facts(conn, facts, "demo", extracted_by="import")
    if res["skipped"]:
        raise RuntimeError(f"demo facts rejected: {res['skipped'][:3]}")
    trades = []
    for n, (s, *_rest) in enumerate(everyone):
        price = _rest[3]
        qty = max(5, round(60000 / price))
        for k, ago in enumerate((900 - 40 * n, 351 - 12 * n)):  # one older lot, one near the 12-month mark
            d = today - timedelta(days=ago)
            while d.isoformat() not in closes[s]:
                d -= timedelta(days=1)
            trades.append({"symbol": s, "trade_type": "buy", "quantity": qty, "price": closes[s][d.isoformat()],
                           "trade_date": d.isoformat(), "trade_id": f"demo-{n}-{k}"})
        mine = [t for t in trades if t["symbol"] == s]
        holdings.append({"symbol": s, "quantity": 2 * qty, "last_price": price,
                         "average_price": round(sum(t["price"] for t in mine) / 2, 2)})
    import_trades(conn, trades, "manual")
    import_holdings(conn, holdings, "manual", as_of=today.isoformat())
    conn.execute("INSERT INTO thesis_condition(symbol, metric, op, threshold, note, created_at)"
                 " VALUES ('DEMOPUMP', 'roce', '>=', 15, 'keeps earning well on its capital', ?)", (today.isoformat(),))
    conn.commit()
    return conn
