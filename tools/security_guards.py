#!/usr/bin/env python3
"""Safety guards. Run: python3 tools/security_guards.py  (exit 1 on any failure)

1. .claude/settings.json denies every broker order/GTT tool and allows none of
   them, and grants no server-wide or shell-wide wildcard.
2. .mcp.json lists only the known broker MCP servers at their official URLs.
3. .gitignore still ignores secrets and local data.
4. No code under src/ or tools/ calls a broker order endpoint: this tool never
   places orders.
5. The 5paisa client's endpoint allowlist holds read-only endpoints only.
6. Skill frontmatter pre-approves no unscoped Bash/Write/Edit/WebFetch or
   wildcard, and skills with side effects run only when the user types them.
7. Subagents declare an explicit tool list without Write/Edit/Bash, only the
   two web researchers may fetch, and every subagent has a maxTurns limit.
8. The PDF downloader (fetch-docs) reaches only the official site, over https.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

ORDER_TOOLS = {
    # Zerodha kite-mcp-server, mcp/post_tools.go
    "mcp__kite__place_order", "mcp__kite__modify_order", "mcp__kite__cancel_order",
    "mcp__kite__place_gtt_order", "mcp__kite__modify_gtt_order", "mcp__kite__delete_gtt_order",
    # 5paisa_MCP, src/tools/*.ts (not used, denied anyway)
    "mcp__fivepaisa__Place_Order", "mcp__fivepaisa__Modify_Order", "mcp__fivepaisa__Cancel_Order",
}
ALLOWED_SERVERS = {
    "indmoney": "https://mcp.indmoney.com/mcp",
    "kite": "https://mcp.kite.trade/mcp",
    # Project memory only (decisions, status, open items). Never portfolio data: see /memory.
    "notion": "https://mcp.notion.com/mcp",
}
REQUIRED_IGNORES = {".env", ".env.*", "creds.json", "data/*", "*.db", "*.pdf", "*.csv",
                    "config/local.toml", "CLAUDE.local.md"}
REQUIRED_DENY = {"Read(.env)", "Read(.env.*)", "Read(**/creds.json)",
                 # sites whose terms forbid automated collection, or second-hand aggregators
                 "WebFetch(domain:nseindia.com)", "WebFetch(domain:bseindia.com)",
                 "WebFetch(domain:screener.in)", "WebFetch(domain:tijorifinance.com)",
                 "WebFetch(domain:trendlyne.com)", "WebFetch(domain:moneycontrol.com)",
                 "WebFetch(domain:tickertape.in)"}
ORDER_CODE = re.compile(
    r"(place_order|modify_order|cancel_order|place_gtt|modify_gtt|delete_gtt|PlaceOrderRequest|"
    r"ModifyOrderRequest|CancelOrderRequest|/orders/regular|/gtt/triggers|V1/PlaceOrder|PlaceSMOOrder)",
    re.IGNORECASE,
)
BROAD_ALLOW = re.compile(r"^(Bash|Bash\(\*\)|Bash\(:\*\)|mcp__[A-Za-z0-9]+(__\*)?|WebFetch|\*)$")


def check_settings(errors: list[str]) -> None:
    path = ROOT / ".claude" / "settings.json"
    perms = json.loads(path.read_text()).get("permissions", {})
    allow, deny = set(perms.get("allow", [])), set(perms.get("deny", []))
    for tool in sorted(ORDER_TOOLS - deny):
        errors.append(f"settings.json: order tool not denied: {tool}")
    for tool in sorted(ORDER_TOOLS & allow):
        errors.append(f"settings.json: order tool is allowed: {tool}")
    for entry in sorted(allow):
        if BROAD_ALLOW.match(entry):
            errors.append(f"settings.json: over-broad allow entry: {entry}")
    for entry in sorted(REQUIRED_DENY - deny):
        errors.append(f"settings.json: missing deny entry: {entry}")


def check_mcp(errors: list[str]) -> None:
    servers = json.loads((ROOT / ".mcp.json").read_text()).get("mcpServers", {})
    for name, spec in servers.items():
        if name not in ALLOWED_SERVERS:
            errors.append(f".mcp.json: unexpected MCP server: {name}")
        elif spec.get("url") != ALLOWED_SERVERS[name] or spec.get("type") != "http":
            errors.append(f".mcp.json: {name} must be type http at {ALLOWED_SERVERS[name]}")


def check_gitignore(errors: list[str]) -> None:
    lines = {ln.strip() for ln in (ROOT / ".gitignore").read_text().splitlines()}
    for rule in sorted(REQUIRED_IGNORES - lines):
        errors.append(f".gitignore: missing rule: {rule}")
    for ln in lines:
        if ln.startswith("!") and ln not in ("!.env.example", "!data/.gitkeep"):
            errors.append(f".gitignore: unexpected negation: {ln}")


def check_no_order_code(errors: list[str]) -> None:
    me = Path(__file__).resolve()
    for folder in ("src", "tools"):
        for f in (ROOT / folder).rglob("*.py"):
            if f.resolve() == me:
                continue
            for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                if ORDER_CODE.search(line):
                    errors.append(f"{f.relative_to(ROOT)}:{i}: order-placement reference")


FIVEPAISA_READ_ONLY = {"GetAccessToken", "V3/Holding", "V1/TradeBook", "V3/NetPositionNetWise"}


def check_dashboard(errors: list[str]) -> None:
    """The dashboard listens on this computer only and offers only the reviewed actions."""
    sys.path.insert(0, str(ROOT / "src"))
    from isa.web import server
    if server.HOST != "127.0.0.1":
        errors.append(f"dashboard: must listen on 127.0.0.1 only, not {server.HOST}")
    extra = set(server.ACTIONS) - {"refresh", "recompute", "report", "fivepaisa_sync"}
    if extra:
        errors.append(f"dashboard: unreviewed actions: {sorted(extra)}")


def check_addons_off(errors: list[str]) -> None:
    import tomllib
    addons = tomllib.loads((ROOT / "config" / "thresholds.toml").read_text(encoding="utf-8")).get("addons", {})
    for name, on in addons.items():
        if on is not False:
            errors.append(f"config/thresholds.toml: add-on {name} must be off by default; turn it on in config/local.toml")


def check_fivepaisa_allowlist(errors: list[str]) -> None:
    sys.path.insert(0, str(ROOT / "src"))
    from isa.brokers import fivepaisa
    extra = set(fivepaisa.READ_ENDPOINTS.values()) - FIVEPAISA_READ_ONLY
    for path in sorted(extra):
        errors.append(f"5paisa client: endpoint not on the read-only list: {path}")


APIFY_ACTOR = "fascinating_lentil/india-stock-fundamentals-scraper"   # Moneycontrol + Screener (rule 4 exception)
TRADINGVIEW_ACTOR = "scrapix/tradingview-screener"                  # cross-check + after-close prices
APIFY_ACTORS = {APIFY_ACTOR, TRADINGVIEW_ACTOR}


def check_apify_allowlist(errors: list[str]) -> None:
    """Apify is reached only through importers/apify_client.py, on Apify's own host, for two named actors."""
    sys.path.insert(0, str(ROOT / "src"))
    from isa.importers import apify_client, apify_fundamentals as af, tradingview as tv
    if set(apify_client.ALLOWED_ACTORS) != APIFY_ACTORS:
        extra = sorted(set(apify_client.ALLOWED_ACTORS) - APIFY_ACTORS)
        errors.append(f"apify_client: allowed actors differ from the reviewed list (extra: {extra})")
    if af.ACTOR != APIFY_ACTOR:
        errors.append(f"apify_fundamentals: actor {af.ACTOR!r} is not the one rule 4 allows ({APIFY_ACTOR})")
    if tv.ACTOR != TRADINGVIEW_ACTOR:
        errors.append(f"tradingview: actor {tv.ACTOR!r} is not the reviewed one ({TRADINGVIEW_ACTOR})")
    if apify_client.API_HOST != "api.apify.com":
        errors.append(f"apify_client: host must be api.apify.com, got {apify_client.API_HOST}")
    for url in (af.RUN_URL, tv.RUN_URL):
        if not url.startswith("https://api.apify.com/v2/acts/"):
            errors.append(f"Apify run URL must be on https://api.apify.com, got {url}")
    for f in (ROOT / "src").rglob("*.py"):
        if f.name != "apify_client.py" and "api.apify.com" in f.read_text(encoding="utf-8"):
            errors.append(f"{f.relative_to(ROOT)}: Apify calls belong only in importers/apify_client.py")


def check_document_fetcher(errors: list[str]) -> None:
    """fetch-docs contacts only the official site over https, never a denied domain, and keeps certificate checks."""
    sys.path.insert(0, str(ROOT / "src"))
    from isa.importers import documents
    denied = {e[len("WebFetch(domain:"):-1] for e in REQUIRED_DENY if e.startswith("WebFetch(domain:")}
    bad = [(f"https://www.{d}/a.pdf", d, (f"www.{d}",)) for d in sorted(denied)]
    bad += [("http://example.com/a.pdf", "example.com", ()), ("https://other.com/a.pdf", "example.com", ()),
            ("https://127.0.0.1/a.pdf", "127.0.0.1", ())]
    for url, site, hosts in bad:
        try:
            documents.check_url(url, site, hosts, denied)
        except documents.DocumentError:
            continue
        errors.append(f"documents.py: check_url allows {url}")
    if re.search(r"_create_unverified_context|CERT_NONE|check_hostname",
                 (ROOT / "src" / "isa" / "importers" / "documents.py").read_text(encoding="utf-8")):
        errors.append("documents.py: certificate checks must stay on")


# Skills that write data, call brokers, fetch the web or start servers: user-typed only.
SIDE_EFFECT_SKILLS = {"daily", "sync", "import", "research", "verify", "dashboard", "thesis", "memory"}
WEB_AGENTS = {"company-researcher", "fact-verifier"}
UNSCOPED = re.compile(r"^(Bash|Write|Edit|NotebookEdit|WebFetch|Bash\(\*\)|Bash\(:\*\)|\*|mcp__[A-Za-z0-9_]+(__\*)?)$")
WRITE_TOOLS = {"Write", "Edit", "NotebookEdit", "Bash"}


def frontmatter(path: Path) -> dict:
    """Minimal YAML frontmatter reader: scalars, folded '>' blocks and '- item' lists."""
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict = {}
    key = None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line.startswith((" ", "\t")) and key:
            item = line.strip()
            if item.startswith("- "):
                out[key] = (out[key] if isinstance(out[key], list) else []) + [item[2:].strip()]
            else:
                out[key] = (str(out[key]) + " " + item).strip()
            continue
        if ":" in line:
            key, val = line.split(":", 1)
            key, val = key.strip(), val.strip()
            out[key] = "" if val in (">", "|", ">-", "|-") else val.strip('"').strip("'")
    return out


def tool_list(value) -> list[str]:
    if isinstance(value, list):
        return [v.strip() for v in value if v.strip()]
    parts, depth, cur = [], 0, ""
    for ch in str(value or ""):  # split on commas outside parentheses
        depth += (ch == "(") - (ch == ")")
        if ch == "," and depth == 0:
            parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur.strip())
    return parts


def check_skills(errors: list[str]) -> None:
    if (ROOT / ".claude" / "commands").is_dir() and any((ROOT / ".claude" / "commands").glob("*.md")):
        errors.append(".claude/commands/: commands live in .claude/skills/<name>/SKILL.md now")
    for f in sorted((ROOT / ".claude" / "skills").glob("*/SKILL.md")):
        rel, fm = f.relative_to(ROOT), frontmatter(f)
        name = fm.get("name") or f.parent.name
        if not fm.get("description"):
            errors.append(f"{rel}: missing description")
        for tool in tool_list(fm.get("allowed-tools")):
            if UNSCOPED.match(tool):
                errors.append(f"{rel}: over-broad allowed-tools entry: {tool}")
            if tool in ORDER_TOOLS or ORDER_CODE.search(tool):
                errors.append(f"{rel}: order tool in allowed-tools: {tool}")
        if name in SIDE_EFFECT_SKILLS and str(fm.get("disable-model-invocation", "")).lower() not in ("true", "yes", "on", "1"):
            errors.append(f"{rel}: side-effect skill needs disable-model-invocation: true")


def check_agents(errors: list[str]) -> None:
    for f in sorted((ROOT / ".claude" / "agents").glob("*.md")):
        rel, fm = f.relative_to(ROOT), frontmatter(f)
        name, tools = fm.get("name", f.stem), tool_list(fm.get("tools"))
        if not tools:
            errors.append(f"{rel}: no explicit tools list (would inherit every tool)")
        for tool in tools:
            base = tool.split("(", 1)[0]
            if base in WRITE_TOOLS or tool == "*":
                errors.append(f"{rel}: subagent may not have {tool}")
            if base in ("WebFetch", "WebSearch") and name not in WEB_AGENTS:
                errors.append(f"{rel}: only {sorted(WEB_AGENTS)} may use {base}")
            if tool in ORDER_TOOLS or ORDER_CODE.search(tool):
                errors.append(f"{rel}: order tool in tools: {tool}")
        if not str(fm.get("maxTurns", "")).isdigit():
            errors.append(f"{rel}: missing maxTurns")


def main() -> int:
    errors: list[str] = []
    for check in (check_settings, check_mcp, check_gitignore, check_no_order_code, check_fivepaisa_allowlist,
                  check_skills, check_agents, check_apify_allowlist, check_dashboard, check_addons_off,
                  check_document_fetcher):
        try:
            check(errors)
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"{check.__name__}: {exc}")
    if errors:
        print("security guards FAILED:")
        for e in errors:
            print(f"  - {e}")
        return 1
    print("security guards passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
