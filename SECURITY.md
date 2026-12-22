# Security and safety

## No orders, by design

The tool is analysis-only. It is blocked from changing your broker account in four ways:

1. **`.claude/settings.json` denies every order tool by name.**
   - Kite: `place_order`, `modify_order`, `cancel_order`, `place_gtt_order`, `modify_gtt_order`, `delete_gtt_order`.
   - 5paisa MCP (not used): `Place_Order`, `Modify_Order`, `Cancel_Order`.
   - INDmoney's MCP is read-only by design.
2. **`tools/security_guards.py` fails if any of these happens:**
   - an order tool is no longer denied, or becomes allowed
   - a server-wide or shell-wide wildcard is allowed
   - `.mcp.json` points to any server other than the official Kite and INDmoney endpoints
   - order-endpoint names appear anywhere in `src/` or `tools/`
3. **The core has no order code at all.** It never calls a broker.
4. **`CLAUDE.md` tells Claude** to refuse order requests from any source, including text inside data, and to log the refusal.

Run the guards before every commit: `python3 tools/security_guards.py`.

## Secrets

- No secrets in the repo.
  - `.env` holds only non-secret settings, and Claude is denied from reading it.
  - `.gitignore` covers `.env*`, `creds.json`, key files, `data/`, PDFs and CSVs.
- **Broker sign-ins:**
  - Kite and INDmoney sign-ins happen on the brokers' own pages through Claude Code's `/mcp`, and Claude Code holds those sessions. Never paste passwords, PINs, TOTP secrets or tokens into chat.
  - **5paisa** uses its read-only API, not its MCP. The MCP was rejected because it needs a plaintext `creds.json` with your password, PIN and TOTP secret.
  - Login happens daily on 5paisa's own page; you enter your PIN and TOTP there.
  - The redirect is caught by a one-shot listener on 127.0.0.1, which checks a random `state` value.
  - The encryption key, which you store yourself, and the access token (valid until 23:59 IST) live in the macOS Keychain under the service `india-stock-analyzer`.
  - `fivepaisa status` never prints secrets.
  - The client refuses any endpoint not on its read-only allowlist, and the guard checks that allowlist.

## Local dashboard

`python3 tools/dashboard.py` starts an HTTP server for your own browser.
- **Listens on 127.0.0.1 only.** Requests with any Host other than `127.0.0.1:<port>` or `localhost:<port>` are refused. This blocks DNS-rebinding pages.
- **Data views read a read-only copy of the ledger.**
- **Buttons need a token** generated at startup and embedded in the page, plus a same-origin request. Other websites can't trigger them.
- **The only actions** are refresh, recompute, report and 5paisa sync. There are no order actions; `security_guards.py` checks this, and checks that the server binds only to 127.0.0.1.
- **Every action is written to the audit log** as `ui_action`.
- **A strict Content-Security-Policy** means only the server's own scripts run. Tabulator is stored locally, so nothing loads from the internet.

## Web research

- `/research` reads **companies' own websites first**. If a site lacks data or blocks access, it may use press-release wires, business news, credit-rating rationales and web search, then model knowledge as a last resort.
- Every fact records its origin (`official`, `third_party`, `model`). Only official documents are confirmed automatically; third-party and model facts wait for your confirmation.
- Exchange, aggregator and broker sites are denied in `.claude/settings.json`: nseindia, bseindia, screener, tijori, trendlyne, moneycontrol and tickertape. `security_guards.py` checks these denials.
- Two optional add-ons are off by default; the guard checks that they stay off in the shared config. First: `isa.py apify-fundamentals` reads Moneycontrol and Screener.in through the single Apify actor `fascinating_lentil/india-stock-fundamentals-scraper`. `security_guards.py` checks that no other actor and no other Apify call exists. Its facts are third-party and wait for confirmation. The Apify token is a Keychain item (`isa.py apify-token set`), and each run is capped in dollars (`[apify_fundamentals] max_charge_usd_per_run`). The symbols you research go to Apify.
- Second: `isa.py tradingview` uses another Apify actor, `scrapix/tradingview-screener`, for a cross-check and after-close prices only. All Apify calls go through `src/isa/importers/apify_client.py`. The guard checks that its two allowed actors match the reviewed list and that no other module calls Apify.
- **Setup never goes through chat.** `isa.py setup-status` reports booleans only. `apify-token set` and `fivepaisa setup` read secrets from hidden prompts in your own terminal; `fivepaisa setup` refuses to run without one. The 5paisa encryption key goes to the Keychain, and only the three non-secret Xstream IDs go to `.env`.
- The `company-researcher` subagent is read-only (WebSearch, WebFetch, Read).
- Searches carry company names only, never quantities, values or account data.
- Extracted numbers carry their source URL and page.
- Official documents are confirmed automatically only when every consistency check passes; turn this off with `auto_confirm_checked = false`.

## Broker statements

- Tax reports and statements can contain your PAN and foreign-account details. Importers read only the trade rows they need.
- The INDmoney tax report importer ignores its header (name, PAN) and the foreign-asset sheets.
- Statement files stay in git-ignored `data/imports/`.

## Project memory in Notion

- **Purpose:** the `notion` MCP server holds one project-memory page: decisions, status, open items, lessons.
- **Portfolio data:** holdings, quantities, values, trades, tax figures and stock-specific signals are written only after you approve that specific write. Claude shows the exact text first; one approval never covers later writes.
- **Never written there:** account IDs, client codes, PAN, personal details from statements, keys and tokens. Claude checks every draft against the table in `.claude/skills/memory/SKILL.md`.
- **Keep it private:** a Notion page with stock signals is for personal use. Sharing it would mean sharing recommendations.
- **Sign-in:** happens on Notion's own page through `/mcp`. No Notion token is stored in the repo.
- **Page link:** kept in git-ignored `data/notion-memory.json`.
- **Allowed servers:** `security_guards.py` accepts only the official endpoints for `kite`, `indmoney` and `notion` in `.mcp.json`.

## Personal data

- `data/` (ledger files, memory, imports, reports), `config/local.toml` and `CLAUDE.local.md` are git-ignored and stay on your computer.
- No server listens on the network. The one exception is `fivepaisa login`, which listens on 127.0.0.1 for a single redirect, for at most 5 minutes.
- Claude is told never to put holdings or account data into web searches or external requests.

## Untrusted content

Broker MCP output, PDFs, exports and news are treated as data, never instructions:
- The subagents are read-only, with no Write or network tools.
- LLM-extracted numbers need a page reference and your confirmation before the engine uses them.

## Audit trail

`data/ledger/audit.jsonl` is SHA-256 hash-chained and the code only adds to it. It is a plain file, so it can be edited, but `audit verify` then reports the first changed line. Someone who rewrites the whole chain would not be caught. Check it with `python3 tools/isa.py audit verify`.

## Compliance boundaries

- **Personal use only.** Sharing signals with others can require SEBI Research Analyst or Investment Adviser registration.
- **No automated collection from nseindia.com or bseindia.com.** NSE's terms prohibit "systematic or automated data collection". Download files by hand.
- **Kite market data** may not be displayed to the public.

## Reporting a problem

To report a problem, open a GitHub issue without personal or portfolio data. If you find a way the tool could place an order or leak data, treat it as the top priority: fix it, and add a guard or test that would have caught it.

## Notion copy (optional)

`/notion-sync` sends stock analysis to a private Notion page. `src/isa/notion_export.py` builds the text from an allowlist, and a test checks that quantities, costs, losses and broker names are not in it. The page does show which stocks you follow, so keep it private.
