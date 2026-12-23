"""Company documents for /research: download, find the useful pages, import the numbers.

Reading a whole annual report costs far more than the ten or so pages that
matter. fetch_documents() downloads PDFs from the company's own site and
writes a text pack holding only the pages with financial statements, the audit
opinion, related parties, shareholding or lender ratios. The document-reader
agent reads the pack and returns short CSV rows; import_rows() turns them into
pending facts, and refuses any number that is not printed on the cited page.

Only the official site and hosts named for it are contacted, over https with
certificate checks. robots.txt and denied domains are respected, a refusal is
never retried, and redirects are checked again.
"""

from __future__ import annotations

import ipaddress
import json
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from pathlib import Path
from typing import Callable

from .common import ImportError_, parse_date, parse_number
from .facts import FLAG_METRICS, METRICS
from .verify import _is_denied, denied_sites, site_of

USER_AGENT = "isa-document-reader/1.0"
DOC_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{1,40}")
SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9&_-]{0,29}")
PAGE_MARK = "=== {id} p.{page} [{kinds}] ==="


class DocumentError(RuntimeError):
    pass


# ---- download -------------------------------------------------------------

def check_url(url: str, site: str, extra_hosts: tuple[str, ...] = (), denied: set[str] | None = None) -> str:
    """The URL's host if it may be fetched, else DocumentError."""
    u = urllib.parse.urlsplit(url)
    host = (u.hostname or "").lower().rstrip(".")
    if u.scheme != "https" or not host or u.username or u.port not in (None, 443):
        raise DocumentError("only plain https URLs are fetched")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise DocumentError("IP addresses are not fetched")
    if "." not in host or host.endswith((".local", ".internal", ".localhost")):
        raise DocumentError(f"not a public host: {host}")
    if _is_denied(host, denied_sites() if denied is None else denied):
        raise DocumentError(f"denied domain: {host}")
    if site_of(url) != site_of(f"https://{site}") and host not in {h.lower() for h in extra_hosts}:
        raise DocumentError(f"{host} is not the official site {site}; name the company's own file host with --host")
    return host


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, allow: Callable[[str], str]):
        self.allow = allow

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.allow(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener(allow: Callable[[str], str]) -> Callable:
    return urllib.request.build_opener(_CheckedRedirects(allow)).open


def _request(url: str) -> urllib.request.Request:
    return urllib.request.Request(url, headers={"User-Agent": USER_AGENT})


def robots_allow(url: str, opener: Callable, cache: dict) -> bool:
    """robots.txt as the standard reads it: missing (4xx) allows, 401/403 or a server error does not."""
    base = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(url))
    if base not in cache:
        rp = urllib.robotparser.RobotFileParser()
        try:
            with opener(_request(base + "/robots.txt"), timeout=20) as r:
                rp.parse(r.read(500_000).decode("utf-8", "replace").splitlines())
        except urllib.error.HTTPError as exc:
            rp.allow_all = 400 <= exc.code < 500 and exc.code not in (401, 403)
            rp.disallow_all = not rp.allow_all
        cache[base] = rp
    return cache[base].can_fetch(USER_AGENT, url)


def download(url: str, dest: Path, allow: Callable[[str], str], cfg: dict, robots: dict,
             opener: Callable | None = None) -> None:
    allow(url)
    opener = opener or _opener(allow)
    limit = int(cfg["max_mb"]) * 1024 * 1024
    try:
        if not robots_allow(url, opener, robots):
            raise DocumentError("robots.txt does not allow it")
        with opener(_request(url), timeout=int(cfg["timeout_secs"])) as r:
            data = r.read(limit + 1)
    except urllib.error.HTTPError as exc:
        raise DocumentError(f"the site answered HTTP {exc.code}; do not retry another way") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise DocumentError(f"could not fetch: {getattr(exc, 'reason', exc)}") from exc
    if len(data) > limit:
        raise DocumentError(f"larger than {cfg['max_mb']} MB ([documents] max_mb)")
    if b"%PDF-" not in data[:1024]:
        raise DocumentError("not a PDF")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)


# ---- choosing pages -------------------------------------------------------

def pdf_pages(path: Path, timeout: int = 90) -> list[str]:
    """Text of each page, with runs of spaces squeezed. Needs poppler's pdftotext."""
    tool = shutil.which("pdftotext")
    if not tool:
        raise DocumentError("pdftotext is not installed (macOS: brew install poppler)")
    try:
        out = subprocess.run([tool, "-layout", "-enc", "UTF-8", str(path), "-"], capture_output=True,
                             timeout=timeout, check=True).stdout.decode("utf-8", "replace")
    except (subprocess.SubprocessError, OSError) as exc:
        raise DocumentError(f"pdftotext could not read it: {type(exc).__name__}") from exc
    pages = out.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    return [re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t]{2,}", "  ", p)).strip() for p in pages]


def _all(*patterns: str) -> Callable[[str], bool]:
    rx = [re.compile(p, re.I) for p in patterns]
    return lambda t: all(r.search(t) for r in rx)


# kind -> (needs a table of numbers, test). A page may be several kinds.
KINDS: dict[str, tuple[bool, Callable[[str], bool]]] = {
    "profit_loss": (True, _all(r"revenue from operations|total income|interest income", r"finance costs?|total expenses",
                               r"profit.{0,40}(before|after) tax|profit.{0,20}for the (year|period)")),
    "balance_sheet": (True, _all(r"total assets|equity and liabilities", r"borrowings|debt securities",
                                 r"other equity|total equity")),
    "cash_flow": (True, _all(r"operating activities", r"investing activities|financing activities")),
    "eps_shares": (True, _all(r"diluted", r"earnings per|EPS", r"paid.?up|weighted average|face value")),
    "audit_opinion": (False, _all(r"auditor.{0,3}s? report", r"\bopinion\b", r"true and fair|unmodified|qualified opinion")),
    "related_party": (True, _all(r"related part(y|ies)", r"transactions?", r"key manage|associate|joint venture|relative")),
    "shareholding": (True, _all(r"promoter", r"mutual funds?|institutions", r"pledged|encumbered|shareholders|FPI|FII")),
    "highlights": (True, _all(r"(financial|performance) highlights|(five|ten|5|10).?years?|key (financial )?(ratios|indicators)",
                              r"revenue|total income", r"EBITDA|net worth|PAT|profit")),
    "lender_ratios": (True, _all(r"G\.?NPA|gross NPA|gross stage 3|CRAR|capital adequacy",
                                 r"NIM|net interest margin|NNPA|net NPA|net stage 3|tier")),
    "dividend": (False, _all(r"(recommend|declar)\w*.{0,120}dividend|dividend.{0,120}(recommend|declar)", r"per (equity )?share")),
}
NUMBER = re.compile(r"\(?-?\d[\d,]*(?:\.\d+)?\)?")


# A page headed like this counts even when its wording is unusual or split over two pages.
TITLES = {"profit_loss": r"profit (and|&) loss|\bP ?& ?L\b|income statement|financial results",
          "balance_sheet": r"balance sheet|assets (and|&) liabilities", "cash_flow": r"cash flows?",
          "audit_opinion": r"auditor.{0,3}s? report", "related_party": r"related part",
          "shareholding": r"shareholding pattern|statement showing shareholding|institutions \((domestic|foreign)\)",
          "eps_shares": r"earnings per share|financial results", "highlights": r"highlights|years?|ratios"}
TITLE_ALONE = ("profit_loss", "balance_sheet", "cash_flow", "shareholding")


def _titled(kind: str, text: str) -> bool:
    return kind in TITLE_ALONE and bool(re.search(TITLES[kind], text[:500], re.I)) and len(NUMBER.findall(text)) >= 25


def _score(kind: str, text: str) -> float:
    """More numbers and a title near the top beat a passing mention; consolidated beats standalone."""
    top = text[:700].lower()
    score = min(len(NUMBER.findall(text)), 150) / 50
    title = TITLES.get(kind)
    if title and re.search(title, top, re.I):
        score += 3
    if "consolidated" in top:
        score += 2
    elif "standalone" in top:
        score -= 2
    return score


def select_pages(pages: list[str], per_kind: dict, max_pages: int, short_doc: int = 0, short_keep: int = 0) -> dict[int, list[str]]:
    """{page number: kinds}, best pages of each kind first, never more than max_pages."""
    ranked: dict[str, list[int]] = {}
    for kind, (table, test) in KINDS.items():
        hits = [i for i, t in enumerate(pages, 1) if (test(t) and (not table or len(NUMBER.findall(t)) >= 15)) or _titled(kind, t)]
        ranked[kind] = sorted(hits, key=lambda i: (-_score(kind, pages[i - 1]), i))[: int(per_kind[kind])]
    chosen: dict[int, list[str]] = {}
    for rank in range(max((len(v) for v in ranked.values()), default=0)):
        for kind, hits in ranked.items():
            if rank < len(hits) and (hits[rank] in chosen or len(chosen) < max_pages):
                chosen.setdefault(hits[rank], []).append(kind)
    # Statements often run on to the next page.
    for i in sorted(chosen):
        if {"cash_flow", "balance_sheet", "profit_loss"} & set(chosen[i]) and i < len(pages) and i + 1 not in chosen \
                and len(chosen) < max_pages and len(NUMBER.findall(pages[i])) >= 30:
            chosen[i + 1] = ["continued"]
    # A results or shareholding filing is short and often badly scanned: add its fullest tables.
    if len(pages) <= short_doc:
        dense = sorted((i for i, t in enumerate(pages, 1) if i not in chosen and len(NUMBER.findall(t)) >= 40),
                       key=lambda i: -len(NUMBER.findall(pages[i - 1])))
        for i in dense[: max(0, min(short_keep, max_pages) - len(chosen))]:
            chosen[i] = ["table"]
    return dict(sorted(chosen.items()))


# ---- packs ----------------------------------------------------------------

def _folder(base: Path, symbol: str) -> Path:
    if not SYMBOL.fullmatch(symbol):
        raise DocumentError(f"bad symbol: {symbol!r}")
    return base / symbol


def fetch_documents(symbol: str, specs: list[dict], site: str, base: Path, cfg: dict,
                    extra_hosts: tuple[str, ...] = (), opener: Callable | None = None,
                    denied: set[str] | None = None) -> dict:
    """Download each document (or take a local PDF) and write one text pack plus an index."""
    folder = _folder(base, symbol)
    index_path = folder / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.is_file() else {}
    robots: dict = {}
    failed, done, pack = [], [], []
    for spec in specs:
        doc = str(spec.get("id") or "")
        try:
            if not DOC_ID.fullmatch(doc):
                raise DocumentError(f"bad document id: {doc!r}")
            url = str(spec.get("url") or "")
            published = parse_date(spec.get("published_at"))
            check_url(url, site, extra_hosts, denied)  # also for a local file: its url says where it came from
            pdf = folder / f"{doc}.pdf"
            if spec.get("file"):
                src = Path(spec["file"]).expanduser()
                if not src.is_file() or src.read_bytes()[:1024].find(b"%PDF-") < 0:
                    raise DocumentError("local file is missing or not a PDF")
                pdf.parent.mkdir(parents=True, exist_ok=True)
                if src.resolve() != pdf.resolve():
                    shutil.copyfile(src, pdf)
            elif not (pdf.is_file() and index.get(doc, {}).get("url") == url):
                download(url, pdf, lambda u: check_url(u, site, extra_hosts, denied), cfg, robots, opener)
            pages = pdf_pages(pdf)
            readable = sum(len(p) > 200 for p in pages)
            chosen = select_pages(pages, cfg["pages_per_kind"], int(cfg["max_pages"]),
                                  int(cfg["short_doc_pages"]), int(cfg["short_doc_keep"]))
            entry = {"url": url, "published_at": published, "file": str(pdf), "pages": len(pages),
                     "kept": {str(k): v for k, v in chosen.items()}}
            if readable < len(pages) / 2:
                entry["needs_image_reading"] = True  # scanned: the reader opens the PDF itself, a few pages at a time
            index[doc] = entry
            for n, kinds in chosen.items():
                pack.append(PAGE_MARK.format(id=doc, page=n, kinds=", ".join(kinds)) + "\n" + pages[n - 1])
            found = {k for v in chosen.values() for k in v}
            done.append({"id": doc, "pages": len(pages), "kept": len(chosen),
                         "not_found": sorted(set(KINDS) - found),
                         **({"needs_image_reading": True, "file": str(pdf)} if "needs_image_reading" in entry else {})})
        except (DocumentError, ImportError_, ValueError) as exc:
            failed.append({"id": doc, "reason": str(exc)})
    out = {"symbol": symbol, "documents": done, "failed": failed}
    if done:
        folder.mkdir(parents=True, exist_ok=True)
        text = "\n\n".join(pack) + "\n"
        pack_path = folder / "pack.txt"
        pack_path.write_text(text, encoding="utf-8")
        with tempfile.NamedTemporaryFile("w", dir=folder, delete=False, encoding="utf-8") as fh:
            json.dump(index, fh, indent=1)
        Path(fh.name).replace(index_path)
        out |= {"pack": str(pack_path), "approx_tokens": len(text) // 3}
    return out


# ---- rows back from the reader --------------------------------------------

def _numbers(text: str) -> list[float]:
    out = []
    for m in NUMBER.findall(text):
        try:
            out.append(abs(float(m.strip("()").replace(",", "").lstrip("-"))))
        except ValueError:
            continue
    return out


SCALES = (1, 10, 100, 1e5, 1e7)  # crore; million; lakh; thousand->crore is 1e4 (below); rupees or shares


def _printed(value: float, numbers: list[float]) -> bool:
    """True if value, or the same figure in another Indian or metric unit, is among the printed numbers."""
    v = abs(value)
    return any(abs(v * k - n) <= max(1e-6 * n, 1e-9) for k in (*SCALES, 1e4) for n in numbers)


def import_rows(symbol: str, rows: list[dict], base: Path) -> tuple[list[dict], list[dict]]:
    """(facts ready for import_facts, refused rows). Dates and URLs come from the index, not the reader."""
    folder = _folder(base, symbol)
    try:
        index = json.loads((folder / "index.json").read_text(encoding="utf-8"))
    except OSError as exc:
        raise DocumentError(f"no documents for {symbol}: run fetch-docs first") from exc
    texts: dict[str, list[str]] = {}
    good, bad = [], []
    for i, r in enumerate(rows, 1):
        try:
            metric, doc = str(r.get("metric") or "").strip().lower(), str(r.get("doc") or "").strip()
            note = str(r.get("note") or "").strip()
            if metric not in METRICS:
                raise DocumentError(f"unknown metric {metric!r}")
            if doc not in index:
                raise DocumentError(f"unknown document {doc!r}")
            value, page = parse_number(r.get("value")), int(str(r.get("page") or "0"))
            if value is None:
                raise DocumentError("no value")
            if doc not in texts:
                texts[doc] = pdf_pages(folder / f"{doc}.pdf")
            if not 1 <= page <= len(texts[doc]):
                raise DocumentError(f"page {page} is not in {doc}")
            scanned = bool(index[doc].get("needs_image_reading"))
            if metric not in FLAG_METRICS and not scanned:
                if note.lower().startswith("calc:"):
                    everywhere = [n for t in texts[doc] for n in _numbers(t)]
                    parts = [n for n in _numbers(re.sub(r"\([^)]*\)", " ", note[5:])) if n not in (2, 10, 100, 365)]
                    missing = [n for n in parts if not _printed(n, everywhere)]
                    if not parts or missing:
                        raise DocumentError(f"calculation parts not in the document: {missing or 'none given'}")
                elif not _printed(value, _numbers(texts[doc][page - 1])):
                    raise DocumentError(f"{value} is not printed on {doc} p.{page}")
            good.append({"symbol": symbol, "metric": metric, "period_end": parse_date(r.get("period_end")),
                         "published_at": index[doc]["published_at"], "value": value, "source": f"{symbol}-{doc}",
                         "source_ref": f"{index[doc]['url']} p.{page}" + (f", {note}" if note else "")
                         + (" [scanned: number not machine-checked]" if scanned else ""),
                         "origin": "official"})
        except (DocumentError, ImportError_, ValueError) as exc:
            bad.append({"row": i, "metric": r.get("metric"), "period_end": r.get("period_end"), "reason": str(exc)})
    return good, bad
