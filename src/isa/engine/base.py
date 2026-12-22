"""Evidence types, point-in-time data access and small numeric helpers."""

from __future__ import annotations

import bisect
import math
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

# Prefer user-entered over imported over (confirmed) LLM-extracted figures.
_SOURCE_RANK = {"user": 0, "import": 1, "llm": 2}

# Metrics quoted per share (or as a share count): a split or bonus changes them, not the business.
PER_SHARE = ("eps", "dividend_per_share", "shares_outstanding")
# A share count changing by more than this between two periods, without matching new
# equity, looks like a split or bonus nobody has recorded.
SHARE_JUMP = 1.4


def recorded_actions(conn: sqlite3.Connection, symbol: str) -> list[tuple[str, float]]:
    """[(ex_date, new shares per old share)] for recorded splits and bonuses, oldest first."""
    try:
        return [(r[0], r[1]) for r in conn.execute(
            "SELECT ex_date, ratio FROM corporate_action WHERE symbol = ? ORDER BY ex_date", (symbol,))]
    except sqlite3.OperationalError:  # database older than schema v3
        return []


@dataclass
class Evidence:
    key: str            # metric name, usable in thesis conditions
    value: float | None
    points: float | None  # -2..+2, None = informational only
    text: str           # plain-language line, e.g. "ROCE 22.0% (>= 20%)"
    as_of: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class BlockResult:
    name: str
    expected: int
    evidence: list[Evidence] = field(default_factory=list)
    veto: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    @property
    def scored(self) -> list[Evidence]:
        return [e for e in self.evidence if e.points is not None]

    @property
    def completeness(self) -> float:
        return min(len(self.scored) / self.expected, 1.0) if self.expected else 0.0

    @property
    def score(self) -> float | None:
        pts = [e.points for e in self.scored]
        if not pts:
            return None
        return max(-2.0, min(2.0, sum(pts) / len(pts)))

    def to_dict(self) -> dict:
        return {"name": self.name, "score": self.score, "completeness": round(self.completeness, 3),
                "evidence": [e.to_dict() for e in self.evidence], "veto": self.veto,
                **({"extra": self.extra} if self.extra else {})}


def band(value: float, cuts: list[tuple[float, float]], floor: float = -2.0) -> float:
    """cuts = [(min_value, points), ...] in descending min_value order."""
    for threshold, points in cuts:
        if value >= threshold:
            return points
    return floor


def cagr(start: float, end: float, years: float) -> float | None:
    if start is None or end is None or start <= 0 or end <= 0 or years <= 0:
        return None
    return ((end / start) ** (1 / years) - 1) * 100


def percentile_rank(value: float, history: list[float]) -> float:
    """Share of history at or below value, 0..100."""
    if not history:
        return 50.0
    below = sum(1 for h in history if h <= value)
    return 100.0 * below / len(history)


def median(xs: list[float]) -> float | None:
    s = sorted(xs)
    if not s:
        return None
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


class Data:
    """Point-in-time view of the database for one evaluation date."""

    def __init__(self, conn: sqlite3.Connection, as_of: date):
        self.conn = conn
        self.as_of = as_of
        self._series_cache: dict[tuple[str, str], list[tuple[str, float, str]]] = {}
        self._price_cache: dict[str, tuple[list[str], list[float], list[float | None]]] = {}
        self._action_cache: dict[str, list[tuple[str, float]]] = {}
        self._break_cache: dict[str, dict | None] = {}

    # ---- share basis -------------------------------------------------------
    # Every per-share figure and price is expressed in the newest share basis the database
    # knows. Restating both sides of a ratio (P/E, P/B) leaks nothing into a past date.
    def actions(self, symbol: str) -> list[tuple[str, float]]:
        """Recorded splits and bonuses already in effect (none dated after all stored data)."""
        if symbol not in self._action_cache:
            acts = recorded_actions(self.conn, symbol)
            if acts:
                newest = [self.as_of.isoformat()]
                for q in ("SELECT MAX(date) FROM price_daily WHERE symbol = ?",
                          "SELECT MAX(as_of) FROM holding_snapshot WHERE symbol = ?"):
                    newest.append(self.conn.execute(q, (symbol,)).fetchone()[0] or "")
                acts = [a for a in acts if a[0] <= max(newest)]
            self._action_cache[symbol] = acts
        return self._action_cache[symbol]

    def _rebase(self, symbol: str, metric: str, period: str, value: float, published: str) -> float:
        """One per-share fact in today's share basis."""
        acts = self.actions(symbol)
        factor = math.prod(r for ex, r in acts if ex > published)  # document predates these
        between = [(ex, r) for ex, r in acts if period < ex <= published]
        if between:
            ratio = math.prod(r for _, r in between)
            if self._on_old_basis(symbol, metric, period, value, published, between[-1][0], ratio):
                factor *= ratio
        return value * factor if metric == "shares_outstanding" else value / factor

    def _on_old_basis(self, symbol, metric, period, value, published, ex, ratio) -> bool:
        """The split fell between the period end and the document. Did the document restate the figure?

        Compare the share count behind the figure with a count known to be after the split. With
        nothing to compare, assume the accounting rule: EPS is restated (Ind AS 33), a year-end
        share count is not, and a dividend is quoted on the shares at the time of the document.
        """
        if metric == "dividend_per_share":
            return False
        if metric == "eps":
            pat = next((v for p, v, _ in self._raw(symbol, "pat") if p == period), None)
            count = pat / value if pat and value and pat * value > 0 else None
        else:
            count = value
        ref = None
        for p, v, pub in self._raw(symbol, "shares_outstanding"):
            if p >= ex and v > 0 and not any(p < e <= pub for e, _ in self.actions(symbol)):
                ref = v / math.prod(r for e, r in self.actions(symbol) if published < e <= p)
                break
        if not count or not ref or count < 0:
            return metric == "shares_outstanding"
        return abs(math.log(count * ratio / ref)) < abs(math.log(count / ref))

    def share_break(self, symbol: str) -> dict | None:
        """Latest unexplained jump in the share count: probably an unrecorded split or bonus.

        Looks at stored share counts and at the count implied by profit / EPS. A jump matched
        by new equity is a real share issue and is not reported.
        """
        if symbol in self._break_cache:
            return self._break_cache[symbol]
        pat = {p: v for p, v, _ in self._raw(symbol, "pat")}
        equity = {p: v for p, v, _ in self._raw(symbol, "total_equity")}
        implied = [(p, pat[p] / e) for p, e, _ in self.series(symbol, "eps")
                   if p in pat and abs(e) >= 0.5 and pat[p] * e > 0]
        found = None
        for counts in ([(p, v) for p, v, _ in self.series(symbol, "shares_outstanding") if v > 0], implied):
            for (p0, a), (p1, b) in zip(counts, counts[1:]):
                q = b / a
                if 1 / SHARE_JUMP < q < SHARE_JUMP:
                    continue
                e0, e1 = equity.get(p0), equity.get(p1)
                if q > 1 and e0 and e1 and e0 > 0 and e1 / e0 - 1 >= 0.5 * (q - 1):
                    continue
                if found is None or p1 > found["period_end"]:
                    found = {"after": p0, "period_end": p1, "ratio": round(q, 2)}
        self._break_cache[symbol] = found
        return found

    def comparable(self, symbol: str, period: str) -> bool:
        """Can per-share figures of this past period be compared with the latest ones?"""
        b = self.share_break(symbol)
        return not b or period >= b["period_end"]

    # ---- facts -------------------------------------------------------------
    def series(self, symbol: str, metric: str) -> list[tuple[str, float, str]]:
        """[(period_end, value, published_at)] known on as_of, oldest first.

        Only facts published on or before as_of and either non-LLM or confirmed.
        One value per period: the best-ranked source, then the latest published.
        Per-share metrics are in today's share basis (recorded splits and bonuses applied).
        """
        raw = self._raw(symbol, metric)
        if metric not in PER_SHARE or not self.actions(symbol):
            return raw
        return [(p, self._rebase(symbol, metric, p, v, pub), pub) for p, v, pub in raw]

    def _raw(self, symbol: str, metric: str) -> list[tuple[str, float, str]]:
        """Facts exactly as the documents state them."""
        key = (symbol, metric)
        if key in self._series_cache:
            return self._series_cache[key]
        rows = self.conn.execute(
            "SELECT period_end, value, published_at, extracted_by FROM fundamental_fact"
            " WHERE symbol = ? AND metric = ? AND published_at <= ?"
            " AND (extracted_by != 'llm' OR confirmed = 1)",
            (symbol, metric, self.as_of.isoformat()),
        ).fetchall()
        best: dict[str, tuple] = {}
        for r in rows:
            rank = (_SOURCE_RANK[r["extracted_by"]], _neg(r["published_at"]))
            cur = best.get(r["period_end"])
            if cur is None or rank < cur[0]:
                best[r["period_end"]] = (rank, r["value"], r["published_at"])
        out = sorted((p, v[1], v[2]) for p, v in best.items())
        self._series_cache[key] = out
        return out

    def latest(self, symbol: str, metric: str) -> tuple[str, float, str] | None:
        s = self.series(symbol, metric)
        return s[-1] if s else None

    def value_years_back(self, symbol: str, metric: str, years: int) -> tuple[str, float] | None:
        """Value for the period about `years` before the latest period."""
        s = self.series(symbol, metric)
        if len(s) < 2:
            return None
        latest = date.fromisoformat(s[-1][0])
        target = latest - timedelta(days=int(365.25 * years) - 45)
        older = [x for x in s if date.fromisoformat(x[0]) <= target]
        if not older:
            return None
        return older[-1][0], older[-1][1]

    def latest_published(self, symbol: str) -> str | None:
        r = self.conn.execute(
            "SELECT MAX(published_at) FROM fundamental_fact WHERE symbol = ? AND published_at <= ?"
            " AND (extracted_by != 'llm' OR confirmed = 1)", (symbol, self.as_of.isoformat())
        ).fetchone()
        return r[0] if r else None

    # ---- prices ------------------------------------------------------------
    def _prices(self, symbol: str):
        if symbol not in self._price_cache:
            rows = self.conn.execute(
                "SELECT date, close, volume FROM price_daily WHERE symbol = ? ORDER BY date", (symbol,)).fetchall()
            dates, closes, vols = [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows]
            for ex, ratio in self.actions(symbol):
                # Brokers restate history when it is fetched after a split, but candles stored
                # earlier are not. A drop of about 1/ratio on the ex-date means they were not.
                i = bisect.bisect_left(dates, ex)
                if i and i < len(dates):
                    move = math.log(closes[i] / closes[i - 1])
                    if abs(move + math.log(ratio)) >= abs(move):
                        continue
                for j in range(i):
                    closes[j] /= ratio
                    vols[j] = vols[j] * ratio if vols[j] is not None else None
            n = bisect.bisect_right(dates, self.as_of.isoformat())
            self._price_cache[symbol] = (dates[:n], closes[:n], vols[:n])
        return self._price_cache[symbol]

    def closes(self, symbol: str) -> tuple[list[str], list[float], list[float | None]]:
        return self._prices(symbol)

    def price_on(self, symbol: str, d: str) -> float | None:
        """Last close on or before date d."""
        dates, closes, _ = self._prices(symbol)
        i = bisect.bisect_right(dates, d)
        return closes[i - 1] if i else None

    def last_price(self, symbol: str) -> tuple[float, str] | None:
        """Latest price: the broker's own last price unless a daily close is newer."""
        dates, closes, _ = self._prices(symbol)
        r = self.conn.execute(
            "SELECT last_price, as_of FROM holding_snapshot WHERE symbol = ? AND as_of <= ?"
            " AND last_price IS NOT NULL ORDER BY as_of DESC LIMIT 1",
            (symbol, self.as_of.isoformat()),
        ).fetchone()
        if r and (not dates or r[1] >= dates[-1]):
            return r[0] / math.prod(x for ex, x in self.actions(symbol) if ex > r[1]), r[1]
        return (closes[-1], dates[-1]) if dates else None


def _neg(iso: str) -> str:
    """Sort key that orders later dates first."""
    return "".join(chr(255 - ord(c)) for c in iso)


def share_break_text(d: Data, symbol: str) -> str:
    b = d.share_break(symbol)
    return (f"share count changed {b['ratio']:g}x between {b['after']} and {b['period_end']} without matching new"
            " equity, which looks like a split or bonus not recorded yet (isa.py corporate-action)") if b else ""
