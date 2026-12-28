"""What /notion-sync may send to Notion: company analysis, never the user's position.

Everything sent is built here from an allowlist of fields. Quantities, costs,
values, weights, profit or loss, trades, tax and broker names are not in it.
Claude copies this output to Notion unchanged.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path

from . import memory

BLOCKS = {"fundamentals": "Fundamentals", "governance": "Governance", "valuation": "Valuation"}
MARKET_FLAGS = {"weak_trend": "Weak trend", "deep_drawdown": "Far below its high", "volume_spike": "Unusual volume"}
COMPANY_TRIGGERS = {"valuation_stretch": "Valuation stretched"}
PROPERTIES = ("Stock", "Name", "Sector", "Label", "Confidence", "Data", "Flags", "Updated")
DISCLAIMER = "Rule-based output for personal use. Not investment or tax advice. Do not share."
# project notes that look like portfolio data or personal details stay local
PRIVATE = re.compile(r"₹|\b(?:rs\.?|inr)\s*\d|\b(?:lakh|crore|qty|quantity|shares?|units|avg|average (?:cost|price)|p&l|profit|loss|"
                     r"tax|stcg|ltcg|holdings?|bought|sold|client|account|demat|pan)\b|\b[A-Z]{5}\d{4}[A-Z]\b|\d{6,}|\S+@\S+",
                     re.IGNORECASE)


def stock_entry(signal: dict, security: dict, thesis: list[dict]) -> dict:
    """Notion properties, page text and a fingerprint of what matters for one stock."""
    blocks = {n: signal["blocks"].get(n, {}) for n in BLOCKS}
    good, weak, neutral = [], [], []
    for n, b in blocks.items():
        for e in b.get("evidence", []):
            p = e.get("points")
            (neutral if not p else good if p > 0 else weak).append(f"{e['text']} ({BLOCKS[n].lower()})")
    missing = [f"{BLOCKS[n]}: {b.get('completeness') or 0:.0%} of inputs" for n, b in blocks.items()
               if (b.get("completeness") or 0) < 0.995]
    done = [b.get("completeness") or 0 for b in blocks.values()]
    data = "Complete" if min(done) >= 0.995 else "None" if max(done) == 0 else "Partial"
    types = [t["type"] for t in signal.get("triggers", [])]
    flags = [MARKET_FLAGS[f["type"]] for f in signal.get("flags", []) if f["type"] in MARKET_FLAGS]
    flags += [text for t, text in COMPANY_TRIGGERS.items() if t in types]
    flags += ["Governance red flag"] if signal.get("veto") else []
    flags += ["Thesis broken"] if "thesis_broken" in types else []
    label, confidence = signal["label"], round(signal["confidence"])

    out = [f"**{label}**, confidence {confidence}/100, as of {signal['as_of']}"]
    if "loss_with_weakening_fundamentals" in types:
        out.append("The label also follows a rule that is explained only in the local report.")

    def section(title: str, lines: list[str]) -> None:
        if lines:
            out.append(f"## {title}\n" + "\n".join(f"- {x}" for x in lines))

    section("For", good)
    section("Against", weak + list(signal.get("veto") or []))
    section("Neutral or not scored", neutral)
    section("Missing data", missing)
    iv = blocks["valuation"].get("extra", {}).get("intrinsic_value") or {}
    if iv.get("low") and iv.get("high"):
        section("Valuation range", [f"₹{iv['low']:,.0f} to ₹{iv['high']:,.0f} per share, from the model's assumptions"])
    detail = {f["type"]: f["detail"] for f in signal.get("flags", []) if f["type"] in MARKET_FLAGS}
    detail.update({t["type"]: t["detail"] for t in signal.get("triggers", []) if t["type"] in COMPANY_TRIGGERS})
    section("Flags", [f"{(MARKET_FLAGS | COMPANY_TRIGGERS)[k]}: {v}" for k, v in detail.items()])
    conditions = [f"{t['metric']} {t['op']} {t['threshold']:g}" for t in thesis]
    section("Thesis conditions", conditions)
    out.append(DISCLAIMER)

    # Prices move daily; a stock is sent again only when something that matters changed.
    matters = [label, round(confidence / 5), sorted(flags), missing, conditions, security.get("sector"),
               sorted((n, e["key"], (e.get("points") or 0) > 0, (e.get("points") or 0) < 0)
                      for n, b in blocks.items() for e in b.get("evidence", []))]
    return {
        "symbol": signal["symbol"],
        "properties": {"Stock": signal["symbol"], "Name": security.get("name") or "", "Sector": security.get("sector") or "",
                       "Label": label, "Confidence": confidence, "Data": data, "Flags": sorted(flags),
                       "Updated": signal["as_of"]},
        "content": "\n\n".join(out),
        "fingerprint": hashlib.sha256(json.dumps(matters, sort_keys=True, default=str).encode()).hexdigest()[:16],
    }


def load_state(path: Path) -> dict:
    state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return {"database_url": None, "data_source": None, "pages": {}, "overview_fingerprint": None, **state}


def save_state(path: Path, state: dict) -> None:
    memory.write(path, json.dumps(state, indent=1, sort_keys=True) + "\n")


def plan(conn, signals: list[dict], state: dict, symbols: list[str] | None = None, limit: int = 0,
         everything: bool = False) -> dict:
    """Stocks whose analysis changed since the last sync."""
    info = {r["symbol"]: dict(r) for r in conn.execute("SELECT symbol, name, sector FROM security")}
    changed, same = [], 0
    for s in signals:
        if s["label"] == "ETF" or (symbols and s["symbol"] not in symbols):
            continue
        thesis = [dict(r) for r in conn.execute(
            "SELECT metric, op, threshold FROM thesis_condition WHERE symbol = ? AND active = 1 ORDER BY id", (s["symbol"],))]
        entry = stock_entry(s, info.get(s["symbol"], {}), thesis)
        known = state["pages"].get(s["symbol"])
        if known and known["fingerprint"] == entry["fingerprint"] and not everything:
            same += 1
            continue
        changed.append({"action": "update" if known else "create", "page_id": known["page_id"] if known else None, **entry})
    changed.sort(key=lambda e: (e["properties"]["Data"] == "None", e["symbol"]))
    followed = {s["symbol"] for s in signals}
    return {"to_send": changed[:limit] if limit else changed, "unchanged": same,
            "left_for_later": max(0, len(changed) - limit) if limit else 0,
            "no_longer_followed": sorted(set(state["pages"]) - followed)}


def mark_sent(state: dict, symbol: str, page_id: str, fingerprint: str) -> None:
    state["pages"][symbol] = {"page_id": page_id, "fingerprint": fingerprint,
                              "sent_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def overview(root: Path, state: dict) -> dict:
    """The project page as it should read now: current facts only, no log, no finished items, no entry dates."""
    held, parts = 0, []
    for kind, title in (("status", "Where things stand"), ("todo", "To do"), ("decision", "How this project works"),
                        ("lesson", "Worth remembering")):
        lines = []
        for x in memory.entries(root, kind):
            if x.startswith(("[x] ", "_Updated")):
                continue
            text = re.sub(r"^(\[ \] )?\d{4}-\d\d-\d\d: ", r"\1", x)
            if PRIVATE.search(text):
                held += 1
            else:
                lines.append(text if kind == "status" else f"- {text}")
        if lines:
            parts.append(f"## {title}\n" + "\n".join(lines))
    content = "\n\n".join(parts)
    mark = hashlib.sha256(content.encode()).hexdigest()[:16]
    return {"changed": bool(content) and mark != state["overview_fingerprint"], "content": content, "fingerprint": mark,
            "held_back_as_private": held}


def save_my_notes(root: Path, symbol: str, text: str, day: date | None = None) -> bool:
    """Copy the "My notes" field the user wrote in Notion into the stock's local notes. True if it was new."""
    text = " ".join(text.split())
    if not text or any(x.endswith(f"From Notion: {text}") for x in memory.entries(root, "stock", symbol)):
        return False
    memory.add(root, "stock", f"From Notion: {text}", symbol, day)
    return True
