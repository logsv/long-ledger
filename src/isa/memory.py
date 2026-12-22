"""Project memory as Markdown files in data/memory/ (git-ignored).

status.md is replaced; the others grow by one dated line per entry.
"""

from __future__ import annotations

import os
import re
from datetime import date
from pathlib import Path

from .storage.files import file_name

FILES = {
    "status": ("status.md", "Current status"),
    "decision": ("decisions.md", "Decisions"),
    "todo": ("open-items.md", "Open items"),
    "lesson": ("lessons.md", "Lessons learned"),
    "log": ("log.md", "Session log"),
}


def folder(ledger: Path) -> Path:
    return ledger.parent / "memory"


def _path(root: Path, kind: str, symbol: str | None) -> tuple[Path, str]:
    if kind == "stock":
        if not symbol:
            raise ValueError("a stock note needs --symbol")
        return root / "stocks" / file_name(symbol, ".md"), symbol
    name, title = FILES[kind]
    return root / name, title


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def add(root: Path, kind: str, text: str, symbol: str | None = None, day: date | None = None) -> Path:
    path, title = _path(root, kind, symbol)
    text = " ".join(text.split())
    if not text:
        raise ValueError("nothing to remember: the text is empty")
    day = day or date.today()
    if kind == "status":
        write(path, f"# {title}\n\n{text}\n\n_Updated {day.isoformat()}_\n")
        return path
    old = path.read_text(encoding="utf-8").rstrip("\n") if path.is_file() else f"# {title}\n"
    box = "[ ] " if kind == "todo" else ""
    write(path, f"{old}\n- {box}{day.isoformat()}: {text}\n")
    return path


def complete(root: Path, number: int) -> str:
    """Tick the n-th open item (numbered as `show` lists them)."""
    path, _ = _path(root, "todo", None)
    lines = path.read_text(encoding="utf-8").split("\n") if path.is_file() else []
    still_open = [i for i, x in enumerate(lines) if x.startswith("- [ ] ")]
    if not 1 <= number <= len(still_open):
        raise ValueError(f"there is no open item {number}")
    i = still_open[number - 1]
    lines[i] = "- [x] " + lines[i][6:]
    write(path, "\n".join(lines))
    return lines[i][6:]


def entries(root: Path, kind: str, symbol: str | None = None) -> list[str]:
    path, _ = _path(root, kind, symbol)
    if not path.is_file():
        return []
    body = [x for x in path.read_text(encoding="utf-8").split("\n") if x.strip() and not x.startswith("# ")]
    return [re.sub(r"^- ", "", x) for x in body]


def show(root: Path, last: int = 10) -> dict:
    todo = [x[4:] for x in entries(root, "todo") if x.startswith("[ ] ")]
    return {"folder": str(root), "status": "\n".join(entries(root, "status")),
            "open_items": {i: x for i, x in enumerate(todo, 1)},
            "decisions": entries(root, "decision")[-last:], "lessons": entries(root, "lesson")[-last:],
            "log": entries(root, "log")[-last:],
            "stocks_with_notes": sorted(p.stem for p in (root / "stocks").glob("*.md"))}
