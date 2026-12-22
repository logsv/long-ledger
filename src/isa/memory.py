"""Project memory as Markdown files in data/memory/ (git-ignored).

status.md is replaced; the others hold one dated line per entry, which can be
added, replaced or removed. log.md is the local history and never leaves the computer.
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


def _numbered(root: Path, kind: str, symbol: str | None, number: int) -> tuple[Path, list[str], int]:
    """The file, its lines, and the line that `show` lists as `number`."""
    path, _ = _path(root, kind, symbol)
    lines = path.read_text(encoding="utf-8").split("\n") if path.is_file() else []
    listed = [i for i, x in enumerate(lines) if x.startswith("- [ ] " if kind == "todo" else "- ")]
    if not 1 <= number <= len(listed):
        raise ValueError(f"there is no {'open item' if kind == 'todo' else kind + ' entry'} {number}")
    return path, lines, listed[number - 1]


def complete(root: Path, number: int) -> str:
    """Tick an open item."""
    path, lines, i = _numbered(root, "todo", None, number)
    lines[i] = "- [x] " + lines[i][6:]
    write(path, "\n".join(lines))
    return lines[i][6:]


def replace(root: Path, kind: str, number: int, text: str, symbol: str | None = None, day: date | None = None) -> str:
    """Rewrite an entry that is out of date. Returns the old text."""
    text = " ".join(text.split())
    if not text:
        raise ValueError("the new text is empty: use remove to drop an entry")
    path, lines, i = _numbered(root, kind, symbol, number)
    old, box = lines[i], "[ ] " if kind == "todo" else ""
    lines[i] = f"- {box}{(day or date.today()).isoformat()}: {text}"
    write(path, "\n".join(lines))
    return old[2 + len(box):]


def remove(root: Path, kind: str, number: int, symbol: str | None = None) -> str:
    path, lines, i = _numbered(root, kind, symbol, number)
    old = lines.pop(i)
    write(path, "\n".join(lines))
    return old[2:]


def entries(root: Path, kind: str, symbol: str | None = None) -> list[str]:
    path, _ = _path(root, kind, symbol)
    if not path.is_file():
        return []
    body = [x for x in path.read_text(encoding="utf-8").split("\n") if x.strip() and not x.startswith("# ")]
    return [re.sub(r"^- ", "", x) for x in body]


def show(root: Path, last: int = 10) -> dict:
    def numbered(kind: str) -> dict[int, str]:
        rows = entries(root, kind)
        if kind == "todo":
            rows = [x[4:] for x in rows if x.startswith("[ ] ")]
        return dict(enumerate(rows, 1))

    return {"folder": str(root), "status": "\n".join(entries(root, "status")), "open_items": numbered("todo"),
            "decisions": numbered("decision"), "lessons": numbered("lesson"), "log": entries(root, "log")[-last:],
            "stocks_with_notes": sorted(p.stem for p in (root / "stocks").glob("*.md"))}
