# Data formats

Every importer accepts **JSON** or **CSV**:
- JSON can be a list of objects, or an object wrapping one list (e.g. `{"data": [...]}`).
- Column names are matched case-insensitively, with common broker aliases.
- Dates may be `YYYY-MM-DD`, `DD-MM-YYYY`, `YYYY-MM-DD HH:MM:SS`, or 5paisa's `/Date(ms+0530)/`.
- Rows that fail validation are skipped and reported. They are never guessed.

Put files in `data/imports/` (git-ignored). `/sync` writes MCP results to `data/imports/mcp/`.

## Holdings: `import-holdings --source kite|indmoney|fivepaisa|manual [--as-of DATE]`

| Field | Aliases |
|---|---|
| symbol | `tradingsymbol`, `symbol`, `ScripName`, `ticker` |
| quantity | `quantity`, `qty`, `Quantity` (Kite `t1_quantity` is added) |
| average price | `average_price`, `avg_price`, `AvgRate`, `buy_avg` |
| last price | `last_price`, `ltp`, `CurrentPrice` |
| isin, exchange, name | optional |

Each import is a snapshot for `as_of` (default: today) per source. Portfolio quantities come from each broker's latest snapshot.

## Trades: `import-trades --source ... [--account NAME]`

| Field | Aliases |
|---|---|
| symbol | as above |
| side | `trade_type`, `transaction_type`, `BuySell` (`buy`/`sell`/`B`/`S`) |
| quantity | `quantity`, `Qty` |
| price | `price`, `average_price`, `Rate` |
| date | `trade_date`, `fill_timestamp`, `ExchangeTradeTime` |
| trade id | `trade_id`, `ExchangeTradeID` |

- Kite Console tradebook CSV works as exported.
- Rows whose product or segment is not delivery equity are skipped: anything other than CNC, D or EQ, such as MIS, intraday or F&O.
- Without a trade id, a stable id is derived, so re-importing the same file creates no duplicates.
- Lots are matched FIFO **per account**, which defaults to the source.

## 5paisa statement: `import-5paisa-statement --file EQUITY_Transaction_*.xlsx [--name-map CSV]`

Columns: Transaction Date, Company Name, Exchange, Type, Quantity, Price, Remarks. There's no ISIN and no trade number, so it is used for events:

| Remarks | Stored as |
|---|---|
| `Split - a:b` | `corporate_action` (ratio b/a). Lots bought before the ex-date are scaled in every account (quantity × ratio, cost ÷ ratio) |
| `OffMarket-In` | Transfer-in lot: original buy date unknown (held at least since the transfer date), cost = statement price if above 0 |
| `Demerger-In-a:b` | Demerger lot: date unknown, cost unknown (to be apportioned per the company's notice) |
| `Buy Trade` / `Sell Trade` | Imported only for a (date, stock) with no Trade Listing trade |

**Splits and bonuses from any other source:** `corporate-action add SYMBOL --ex-date YYYY-MM-DD --kind split|bonus --ratio N`. The ratio is new shares per old share: 2 for a 1:1 bonus, or for a face value change from ₹10 to ₹5. `corporate-action suspected` lists share-count jumps that look unrecorded. Actions apply to tax lots in every account and to EPS, dividends and share counts.

**Company names** are matched in this order:
1. `name-map.csv`
2. Exact normalised name.
3. A unique prefix in either direction (5paisa cuts names to about 20 characters).
4. A unique name containing all the words.

Anything else is listed in `unmatched_names`.

## INDmoney tax report: `import-indmoney-tax --file consolidated_tax_report_<FY>.xlsx`

- Reads the **Indian Stocks** and **Equity/Non-Equity ETFs** sections of the LTCG and STCG sheets. Each row (name, ISIN, redemption date, purchase date, units, per-unit sell and buy) becomes a BUY and a SELL for the `indmoney` account. The trade ids start `indtax|`, so re-imports are de-duplicated.
- Mutual funds, US stocks, dividends and the Schedule FA, FSI and TR sheets are ignored. So is the header with your name and PAN.
- These trades cover only sold shares, so they never set the account's history start date. Current holdings stay as estimated opening lots.

## Prices: `import-prices --symbol SYM --source NAME [--index]`

Columns: `date, open, high, low, close, volume`. Kite's raw candle arrays `[date, o, h, l, c, v]` also work.
- Use `--index` for an index such as `NIFTY 500`, which enables relative strength.
- A file with a `symbol` column can hold several stocks; leave out `--symbol`.

## Classification: `import-classification --file <INDmoney reply> [--map keys.json]`

Pass INDmoney's net-worth/holdings MCP reply as saved: either `{"result": "<json>"}` or JSON with a `holdings` list. Each row has `investment_code`, `investment`, `assetclass_l2` and `market_cap`.
- Rows are matched to your securities by a stored INDmoney key, by `--map` (`[{"ind_key", "symbol" | "isin"}]`, built with INDmoney's lookup tool), or by an exact company name.
- Unmatched rows are listed, never guessed.
- ETFs (non-equity asset class, or a name containing ETF or BeES) get `is_etf = 1` and no market-cap bucket.

## Securities: `import-securities`

Columns: `symbol, isin, name, exchange, sector, industry`.
- Sector drives the sector caps.
- Industry (or sector, when industry is not set) defines the valuation peers.
- Or set one stock at a time: `python3 tools/isa.py security SYM --sector "..." --industry "..."`.

## Facts: `import-facts --source NAME [--extracted-by import|user|llm]`

Long format, one number per row:

```
symbol,metric,period_end,published_at,value,source_ref
HDFCBANK,pat,2026-03-31,2026-04-19,70000,annual-report-FY26.pdf p.212
HDFCBANK,promoter_pct,2026-09-30,2026-10-15,0,shareholding Q2FY27
```

- **`published_at`** is the date the number became public. The engine never uses a fact before this date (point-in-time).
- Amounts are in **INR crore**; shares in **crore**; percentages are plain numbers (12.5 means 12.5%); flags are 0 or 1.
- `--extracted-by llm` facts **must** have a `source_ref` and stay pending until `confirm-facts`.
- For the same period, user and import figures take precedence over LLM figures.

**Checks and confirmation:**
- `check-facts [--symbol S] [--source DOC]` lists suspected extraction errors.
- `confirm-facts --source DOC` confirms a whole document, only if it has no issues.
- `/research` does both automatically when `[research] auto_confirm_checked = true`.

**Cross-verification (`/research` and `/verify`):**
- `verify-targets [--symbol S]` lists pending facts **without values**, with `avoid_sites` (the first reading's site and sites already tried) and `denied_sites` (from `.claude/settings.json`).
- `verify-facts --file F` takes the `fact-verifier` reply `{"readings": [{"fact_id", "value", "source_url", "source_ref", "note"}]}`. Each reading is stored in `fact_verification` with a verdict: `match` (confirmed, audited as `fact_verified`), `mismatch`, `check_issue`, `not_found`, `not_independent` (same registrable domain), `no_source` or `denied_source`.
- Tolerances are in `[verification]` of `thresholds.toml`: 1% relative for amounts, 0.1 points for percentages, exact for flags.

Run `python3 tools/isa.py metrics` for the full catalogue:

| Group | Metrics |
|---|---|
| Lenders (annual) | `advances`, `gnpa_pct`, `nnpa_pct`, `car_pct`, `nim_pct`, `roa_pct`, `cost_to_income_pct` |
| Annual financials | `revenue`, `ebitda`, `ebit`, `pat`, `eps`, `total_equity`, `total_debt`, `cash`, `interest_expense`, `cfo`, `capex` (positive), `dividend_per_share`, `shares_outstanding` |
| Working capital | `receivable_days`, `inventory_days`, `payable_days` |
| Governance | `rpt_pct_revenue`, `auditor_qualified`, `auditor_resigned` |
| Shareholding (quarterly) | `promoter_pct`, `promoter_pledge_pct`, `fii_pct`, `dii_pct`, `mf_pct` |

## Setup: `setup-status`, `apify-token set`, `fivepaisa setup`

- **`setup-status`** reports, as booleans only, whether the Apify token is in the Keychain and whether 5paisa's three settings, encryption key and session are in place. `run_in_your_terminal` lists the commands still needed.
- **`apify-token set`** stores the Apify token in the Keychain from a hidden prompt. It's used by `apify-fundamentals` and `tradingview`.
- **`fivepaisa setup`** must be run in your own terminal; it refuses to run otherwise.
  - It asks for `FIVEPAISA_USER_KEY`, `FIVEPAISA_USER_ID` and `FIVEPAISA_CLIENT_CODE` (non-secret, written to `.env`, keeping every other line) and the encryption key (hidden, stored in the Keychain).
  - Press Enter to keep a value that's already set.
  - Nothing is printed back, and nothing is written if a required value is missing.

## TradingView cross-check and prices: `tradingview [SYMBOLS] [--top N] [--dry-run] [--no-prices]`, `cross-check [SYMBOL]`

Reads TradingView's public screener through the Apify actor `scrapix/tradingview-screener`. It uses the same Keychain token as `apify-fundamentals`; each run is capped by `[tradingview] max_charge_usd_per_run`, and the actor is free today. The raw reply is saved to `data/imports/tradingview/`.

- **Cross-check**, stored in the `external_check` table and shown by `analyze` under `external_checks`, never as facts:
  - TradingView's `total_revenue_fy` and `net_income_fy` (rupees → crore) are compared with stored `revenue` and `pat`.
  - Its "fy" has no date, so the fiscal year is anchored on **revenue**: the stored year whose revenue matches within `tolerance_pct`.
  - Status per metric:
    - `match` or `mismatch` (with `period_end` and `diff_pct`)
    - `period_unclear`: revenue matches none of the two latest stored years
    - `no_stored_value`
  - A re-run replaces the previous result.
- **Prices:** today's bar is stored, with source `tradingview`, only for stocks with no price today. It happens only on a weekday after `prices_after_ist` (15:35), and a bar identical to the last stored day (a holiday) is skipped. `--no-prices` turns this off.
- TradingView's RSI, moving averages, ratings and valuation are not used: labels come only from the engine.

## Third-party fundamentals: `apify-fundamentals [SYMBOLS] [--top N] [--dry-run]`

Reads Moneycontrol and Screener.in through the Apify actor `fascinating_lentil/india-stock-fundamentals-scraper`. This is the only allowed route to those two sites (CLAUDE.md rule 4).

- **Setup:** `python3 tools/isa.py apify-token set` stores the token in the macOS Keychain. It reads from a hidden prompt, or from stdin when piped.
- **Symbols:** without arguments, equity holdings by weight, then the watchlist. `--top N` keeps the first N.
- **Cost:** about $0.002 per stock (`price_per_stock_usd`). A run whose estimate exceeds `max_charge_usd_per_run` is refused before any call, and Apify enforces the same cap. `--dry-run` shows the symbols and the estimate and calls nothing.
- **Raw reply:** saved to `data/imports/apify/fundamentals-<timestamp>.json` for audit.

| Actor field | Fact | `period_end` |
|---|---|---|
| `annualResults[].revenueCrore` / `netProfitCrore` / `eps` | `revenue` / `pat` / `eps` | Each fiscal year end (`Mar 2026` → `2026-03-31`) |
| `promoterHoldingPercent` / `fiiHoldingPercent` / `diiHoldingPercent` | `promoter_pct` / `fii_pct` / `dii_pct` | The latest quarter in the actor's quarterly results (skipped when there are none) |

- `published_at` is the scrape date, never earlier than the real publication, so point-in-time holds.
- `source` is `apify-screener`, `origin` is `third_party`, and `source_ref` names the Screener page and scrape date. These figures come from Screener's consolidated view. Moneycontrol is used only for the agreement check.
- Facts stay **pending** until confirmed by id (`pending-facts`, then `confirm-facts ID ...`). `confirm-facts --source apify-screener` refuses them. Their source is a denied site, so `verify-facts` never confirms them and `verify-targets` leaves them out.
- **Re-running:** an unchanged number keeps its confirmation, and a changed number goes back to pending.
- Price, P/E, market cap and the other snapshot values are kept only in the raw file. The engine computes those itself.
- Each stock's Moneycontrol and Screener agreement score and flags are returned under `comparison`.

## Thesis conditions: `thesis add SYMBOL METRIC OP THRESHOLD [--note TEXT]`

- `METRIC` is any evidence key the engine shows (`revenue_cagr_3y`, `roce`, `debt_to_equity`, `promoter_pledge_pct`, …) or a raw fact metric.
- `OP` is one of `> >= < <=`. Quote it in the shell.
- When a condition fails, the stock gets a `thesis_broken` trigger.

## The ledger: `data/ledger/`

Your records, as plain files. `ISA_DATA_DIR` picks another folder.

| File | Holds |
|---|---|
| `trades.csv`, `holdings.csv`, `corporate-actions.csv` | Trades, holding snapshots per broker and date, splits and bonuses |
| `securities.csv`, `watchlist.csv`, `thesis.csv` | Names, sectors and ISINs; stocks you watch; thesis conditions |
| `prices/<SYMBOL>.csv` | Daily prices |
| `facts/<SYMBOL>.json` | Company figures with source, date and whether they are confirmed |
| `analysis/<SYMBOL>.json` | Every stored label with its evidence, newest first |
| `imports.csv`, `research-runs.csv`, `fact-checks.csv`, `external-checks.csv` | What was loaded, researched and checked |
| `audit.jsonl` | Hash-chained log, one event per line |

**Reading** them in Excel or any editor is fine. **Editing** works too, with care:
- Leave `id` blank for a row you add. Dates are `YYYY-MM-DD`, and numbers have no commas.
- Excel changes dates and long trade ids when it saves a CSV. Import those columns as text, or use a text editor.
- The next command checks every file and stops with the file and record if something is wrong. Nothing is guessed or dropped.
- Don't edit `audit.jsonl`: `isa.py audit verify` reports the first changed line.

**Backup:** copy the `data/` folder while no command is running.
