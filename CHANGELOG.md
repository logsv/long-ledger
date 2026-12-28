# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- **`isa.py fivepaisa trades`:** shows today's 5paisa trades without storing them.
- **[Command reference](docs/COMMANDS.md):** every slash and terminal command in one page, with when to use each, examples and fixes for common errors.
- **Your data is now plain files** in `data/ledger/`: CSV for records, JSON for company facts and analysis. Results are the same as before. Run `isa.py migrate-files` once to move an old `data/isa.db`; it checks every record and keeps the old file in `data/backups/`.
- **Project memory in Markdown** (`data/memory/`, `isa.py memory`), including notes per stock.
- **`/notion-sync`:** keeps a readable copy of stock analysis on your private Notion page and brings your notes back. It never sends quantities, values, trades or tax.
- **Demo mode:** `isa.py demo` builds a made-up portfolio in its own folder with a report; `tools/dashboard.py --demo` shows it.
- **Backtest:** `isa.py backtest` replays past labels with only the facts public then, and compares the returns that followed with the index.
- **The dashboard is in git again**, now checked by the safety guard.
- **Bank, NBFC and housing-finance scoring** (`src/isa/engine/lenders.py`): asset quality, capital, margins, loan growth and returns, valued on return over book. Before, lenders were scored on debt/equity and ROCE like manufacturers. Seven new fact metrics; `/research` collects them.
- **Loss set-off and carry-forward** (s.108 and s.111) in tax estimates. List earlier years' losses in `config/local.toml`. Loss-making lots show the tax they would save, and lots sold together share one exemption.
- **Your own settings** go in git-ignored `config/local.toml`, laid over the shared defaults (see `config/local.example.toml`). Unknown names are errors.
- **Evidence gate for positive labels:** BUY and ACCUMULATE now need fundamentals, governance and valuation data (`[evidence_gate]` in `config/weights.toml`). Otherwise the label is HOLD, with a note naming the missing blocks. TRIM and SELL are not gated.
- **TradingView cross-check and prices** (`src/isa/importers/tradingview.py`, `isa.py tradingview`, `isa.py cross-check`):
  - TradingView's latest annual revenue and PAT, through the Apify actor `scrapix/tradingview-screener`, are compared with stored facts. The fiscal year is anchored on revenue and never guessed.
  - Results go to the new `external_check` table (schema v7) and appear in `/analyze`, `/research` Step 4b and `/sync` Step 3b. They are never facts or labels.
  - It also stores after-close daily prices for stocks with no price today.
  - All Apify calls now go through `apify_client.py`, and the guard checks its two allowed actors.
- **Setup through the terminal** (`isa.py setup-status`, `isa.py fivepaisa setup`):
  - `/research`, `/analyze`, `/sync` and `/daily` check what's configured first. When the Apify token or 5paisa setup is missing, Claude opens the setup command in your terminal, and you type secrets at hidden prompts, never in chat.
  - `fivepaisa setup` writes the three Xstream IDs to `.env` and the encryption key to the Keychain.
- **Third-party fundamentals through Apify** (`src/isa/importers/apify_fundamentals.py`):
  - `isa.py apify-fundamentals` reads Moneycontrol and Screener.in through one Apify actor, `fascinating_lentil/india-stock-fundamentals-scraper`. It stores annual revenue, PAT and EPS, and promoter, FII and DII holdings, as pending `third_party` facts.
  - `isa.py apify-token` keeps the Apify token in the Keychain.
  - CLAUDE.md rule 4 now has this one exception; WebFetch to those sites stays denied.
  - Safeguards: a per-run dollar cap and `--dry-run`, a guard that allows only this actor, and the raw reply saved to `data/imports/apify/`.
- `/research` picks what to research: with no arguments it shows counts per bucket and asks. The buckets are **new** (never researched), **incomplete** (last run failed or partial, partial data, pending facts) and **stale** (a newer annual report or shareholding quarter is due). `--top N` and `--range A-B` (weight ranks) limit the run.
- `research-targets --summary`, `--only`, `--range`, `--older-than`, `--as-of`; each target carries `rank`, `buckets` and `reasons`.
- `research-log` records each research outcome (ok, partial, failed) with a note, so failures can be retried. Schema v4 adds the `research_run` table.
- `/research` sources in tiers: the company's own site (now including press releases) first; press-release wires, business news, credit-rating rationales and web search when the site lacks data or blocks access; model knowledge last. Each fact stores its `origin` (schema v5). Third-party and model facts are never auto-confirmed. The researcher also returns recent news and which sources it tried.
- **Scorecard** per stock (`src/isa/scorecard.py`, `isa.py scorecard`): P/E with its own history, P/B, dividend yield, price vs fair value, ROCE, ROE, cash conversion, revenue and EPS growth, debt/equity, interest cover, promoter holding and pledge, plus your annualised return on open lots (total return under a year). Colours reuse the engine's bands. Shown in the HTML report, `/analyze` and the local dashboard (Position / Business / Valuation views and a scorecard panel).

- **`/daily`**: sign-in check for Kite, INDmoney and 5paisa, sync, today's signals and a short summary. `isa.py daily` returns day change, top movers, label changes, new flags and triggers since the last stored signals, limit breaches, lots turning long-term within 30 days, and open items.

- **Charts** (`src/isa/charts.py`), plain SVG shared by the HTML report and the dashboard, with hover values, legends or direct labels, "Show data" tables, and light and dark colours from a colour-blind-checked palette: holdings vs invested vs NIFTY 500 (with your return per year and the index's on the same dates), allocation against limits, return per year by stock, lots turning long-term; tax-lot charts (gains by tax type with exemption left, holding age, value turning long-term by month); per stock price with your trades, P/E against its own history, and business trend.
- **Sell check** (`src/isa/sellcheck.py`, `isa.py sell-check`): fundamentals (score now vs a year ago, point-in-time), trend, future (thesis conditions and news) and team and governance, each OK / Watch / Concern / No data with reasons, plus tax if sold now. Charts: score history, price vs NIFTY 500, promoter holding and pledge. Used by `/sell-review`, the dashboard and the report; it never changes the label.

### Changed (setup)
- `ISA_DB_PATH` is replaced by `ISA_DATA_DIR` (a folder).
- **Apify and TradingView are add-ons, off by default.** Turn them on under `[thresholds.addons]` in `config/local.toml`.
- **Your investor profile** moved to git-ignored `CLAUDE.local.md` (see `CLAUDE.local.example.md`). Docs and tests now use made-up companies.
- The README is a short quickstart; the details are in `docs/GUIDE.md`.

### Fixed
- **5paisa trades were skipped on sync** when 5paisa sent a `TradeType` column: the buy or sell side now comes from `BuySell`.
- **Splits and bonuses no longer distort per-share figures.** EPS, dividends, share counts and prices are put on today's share basis using recorded splits and bonuses, so P/E, growth, dilution and P/E history compare like with like. A figure the company already restated is not adjusted twice. Per-share thesis conditions written before a split are scaled too.
  - A share-count jump without matching new equity is treated as an unrecorded split or bonus: growth, dilution and P/E history across it are left unscored, with a note. `isa.py corporate-action suspected` lists them; `corporate-action add` records one.
- **The intrinsic-value range now subtracts net debt.** Before, debt had no effect on it. Without a debt figure there is no range.
- **Missing debt no longer counts as zero debt.** Debt/equity, ROCE and EV/EBITDA (current and historical), and ROCE in the business-trend chart, are left out when no debt figure is stored. Before, a stock with no debt data got the top debt score. A stored debt of 0 still counts as debt-free. Labels can change on the next run; signals record engine version `1.0.0-dev`.
- **Double counting with INDmoney.** INDmoney's holdings are totals across the Kite and 5paisa accounts linked to it, and they were added on top of the quantities fetched from Kite and 5paisa. Now only the part of INDmoney's total beyond them counts as INDmoney's own (`src/isa/holdings.py`), in positions, weights, tax lots and reconciliation, and each overlapping stock gets a reconciliation note. On the real data this brought the total in line with INDmoney's own net worth (within 0.3%).
- Return per year now uses the broker's cost (the figure P&L uses), spread over the open lots' buy dates, so it no longer disagrees with P&L.

### Changed
- Price: the broker's last price now wins over a daily close from the same day; a daily close is used only when newer. This applies to the engine too, so valuation uses the same price as the portfolio.

## [0.7.1] - 2026-11-15

### Changed
- **The dashboard code is no longer in the repository.** Commit `9988d68` is reverted; the code is now **git-ignored and kept on this machine only**.
  - Ignored paths: `src/isa/web/`, `tools/dashboard.py`, `tests/test_web.py`.
  - The `serve` CLI command is gone; start the dashboard with `python3 tools/dashboard.py` or `/dashboard`.
  - The dashboard registers its own `ui_action` audit event type.
  - The `/dashboard` command, the skill file and this documentation stay in git.

## [0.7.0] - 2026-11-15

### Added
- **Local dashboard** (http://127.0.0.1:8770). Its code moved out of git in 0.7.1.
  - Built from a standard-library server and Tabulator 6.3.1 (MIT), stored locally after downloading it with bun.
  - **Tabs:** Overview, Holdings, Trades, Tax lots, Data quality.
  - **Tables:** column filters, search, quick filters, grouping with subtotals, CSV export, and click-through from a holding to its trades and lots.
  - **Buttons:** Refresh, Recompute signals, Export HTML report, 5paisa sync.
- **Security:**
  - loopback-only binding and Host-header check
  - read-only data views
  - a per-run action token and Origin check
  - a strict CSP
  - `ui_action` audit events
  - a new `security_guards.py` check
- 8 server tests (66 in total).

## [0.6.2] - 2026-11-15

### Added
- **"Brokers" column** in the report's holdings table. It lists each broker holding the stock with its quantity, for example "Zerodha 340, INDmoney 377". The portfolio JSON gains `by_account`.

## [0.6.1] - 2026-11-15

### Fixed
- **Column matching** ignores case, spaces and underscores, so Kite Console's `.xlsx` tradebook ("Trade ID", "Trade Type") imports like its CSV.
- **The two-column `name-map.csv` loads correctly.**

## [0.6.0] - 2026-11-15

### Added
- **`import-5paisa-statement`:** the 5paisa EQUITY Transaction statement.
  - **Splits and bonuses** are recorded as corporate actions (schema v3) and applied to lots in every account.
  - **Off-market transfers in** become lots with an unknown original buy date.
  - **Demerger shares** become lots with an unknown cost.
  - **Trades** are added only for days the Trade Listing doesn't cover.
  - **Company names** are matched deterministically, with an optional `name-map.csv`.
- **Lot origins:** `trade`, `opening`, `transfer_in`, `demerger`. Reconciliation reports transfer and demerger lots separately.
- **Tax view:** shows "cost unknown" for demerger lots.

### Fixed
- **Estimated opening lots** are now expressed in the share count of their date. Pre-split sells match them correctly, and later splits scale them.

## [0.5.1] - 2026-11-15

### Added
- **`import-indmoney-tax`:** INDmoney consolidated tax reports.
  - Every realised Indian stock and ETF sale becomes a BUY + SELL pair with exact dates and prices.
  - The FY 2026-27 totals match the report summary exactly (sell ₹1,09,366, buy ₹75,188).
  - The name, PAN and non-equity sheets are ignored.
- **`.xlsx` reader** can pick a sheet by name.

### Fixed
- **FIFO only matches a sale to lots bought on or before the sale date.** Before this, an estimated opening lot dated after a sale could absorb it.
- **Tax-report trades no longer set an account's history start date,** because they cover sold shares only.

## [0.5.0] - 2026-11-15

### Added
- **`/research` by company name:** `research-targets "Demo Motors" DEMOPUMP ...`. Names resolve to known stocks; vague or ambiguous names are returned for you to choose; new companies are identified by the researcher and added to the watchlist.
- **`coverage` command.**
- **Report:**
  - a company name under each symbol
  - a "Company data" column (years stored, latest shareholding quarter, source site, pending facts)
  - a summary card for coverage by value
  - "before <date> (est.)" for opening lots
  - an alert for sells with no earlier buy
- **Native `.xlsx` import** (standard library only), with header-row detection and Excel serial dates.
- **5paisa Trade Listing format:** Buy Qty / Sell Qty, Trade No, Market Rate.
  - Symbols are resolved by ISIN, or by an exact company-name match that also records the ISIN.
  - Unknown ISINs are listed so `/import` can look them up through Kite.
- **Estimated opening lots** for shares held before the earliest imported trade.
  - Broker quantities now reconcile.
  - Their term is `unknown` until 12 months after the latest possible buy date, and they're taxed at the STCG rate as a worst case.
- **INDmoney average cost** from `invested_amount`.

### Fixed
- A trade number repeated on different rows of one file is no longer dropped as a duplicate.

## [0.4.0] - 2026-11-15

### Added
- **`/research`**: automated company data from companies' own websites.
  - Gathers annual financials, quarterly shareholding and pledge, auditor opinion, related-party transactions and sector.
  - Done by the new read-only `company-researcher` subagent.
- **`check-facts`**: unit and consistency checks (EPS vs PAT ÷ shares, EBIT ≤ EBITDA ≤ revenue, % ranges, revenue jumps).
- **`confirm-facts --source DOC`**: confirms a whole document, refusing any document with issues. `[research] auto_confirm_checked` (default true) confirms clean documents automatically.
- **`research-targets`**: a work queue by portfolio weight.
- **Exchange and aggregator domains** denied for WebFetch in settings, enforced by the guard.
- 51 tests in total.

## [0.3.0] - 2026-11-15

### Added
- **Broker-only monitoring.** Data comes only from Kite, INDmoney and 5paisa.
  - **Classification from INDmoney** (`import-classification`): asset class, market-cap bucket and ETF flag for every holding across brokers. Rows are matched by stored INDmoney key, ISIN mapping or exact company name.
  - **Market regime block (a)** from Kite index data: NIFTY 500 and NIFTY 50 against their 200-DMA, India VIX percentile, breadth of your holdings, and sector-index rotation. It counts in the composite only when company data exists.
  - **Monitoring flags:** `weak_trend`, `deep_drawdown`, `volume_spike`, `loss_from_cost`. These are review prompts, never labels.
  - **ETF label** for gold, silver, liquid and index ETFs.
  - **New caps:** gold + silver at 15% and small caps at 60% (defaults in `config/thresholds.toml`).
  - **Report:** market and allocation sections.
- `/sync` now also pulls index and VIX history and INDmoney's classification.
- `market` CLI command.
- Schema v2 with automatic migration.
- 48 tests in total.

## [0.2.0] - 2026-11-15

### Added
- **5paisa Xstream API client** (read-only): `fivepaisa status | login | token | sync | logout`.
  - Covers holdings, today's delivery trades and daily cash-segment candles.
  - Login uses 5paisa's own page with a 127.0.0.1 callback that checks `state`.
  - The encryption key and access token live in the macOS Keychain.
  - An endpoint allowlist is enforced by the client and by `security_guards.py`.
- `.env` loading for non-secret settings.
- 13 new tests using a fake 5paisa server (41 in total).

## [0.1.0] - 2026-11-14

### Added
- **Claude Code workspace.**
  - `CLAUDE.md` with the hard rules: no orders, code decides, personal use, no automated NSE/BSE access.
  - Slash commands: `/sync`, `/import`, `/portfolio`, `/analyze`, `/sell-review`, `/thesis`, `/report`.
  - The `stock-analysis` skill.
  - Read-only subagents: `filing-reader`, `governance-checker`, `news-summarizer`.
- **Broker MCP config** for Zerodha Kite and INDmoney (`.mcp.json`), with every Kite and 5paisa order or GTT tool denied in `.claude/settings.json`.
- **Deterministic core** (`src/isa`, standard-library Python):
  - SQLite storage with versioned schema.
  - Importers for broker holdings and trades (Kite, INDmoney, 5paisa formats), daily prices, a sector/industry list, and fundamental and shareholding facts.
  - LLM-extracted facts need a page reference and confirmation.
- **Scoring engine:**
  - fundamentals, governance (with vetoes) and valuation blocks
  - an intrinsic-value DCF range
  - technical timing advice
  - labels, confidence and "why"
  - sell triggers: thesis broken, a loss with weakening fundamentals, valuation stretch
- **Tax view:** FIFO lots per demat; STCG 20% (s.196) and LTCG 12.5% above ₹1.25 lakh (s.198) under the Income-tax Act, 2025; long-term dates and wait hints.
- **Portfolio view:** weights, sector exposure, caps (10% / 25%) and broker reconciliation.
- **Self-contained HTML report.**
- **Append-only, hash-chained audit log.**
- **`tools/security_guards.py`**, 28 unit and end-to-end tests, and a CI workflow.

### Not yet included
- The macro, sector and events blocks.
- CAS PDF parsing.
- Loss set-off and grandfathering in the tax view.
- Backtesting.
