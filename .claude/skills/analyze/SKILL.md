---
name: analyze
description: Full breakdown of one stock from the engine: label, confidence, block scores and evidence, vetoes, valuation assumptions, timing, triggers and tax lots. Use when the user asks about a single stock.
argument-hint: "<SYMBOL>"
arguments: symbol
allowed-tools: Bash(python3 tools/isa.py:*)
---

# /analyze <SYMBOL>: full breakdown for one stock

1. Run `python3 tools/isa.py analyze $symbol` and `python3 tools/isa.py scorecard $symbol`. If the stock is new, suggest `python3 tools/isa.py watch add <SYMBOL>`, then `/sync` for prices and `/import` for fundamentals.
2. Present from the JSON only:
   - **Scorecard first:** the four questions (Is it cheap? Is it a good business? Is it growing? Is it safe?) as a short table of the 12 metrics with value, colour (`tone`) and `text`, then **your return per year** (`your_return.text`). Show missing metrics as "–" with their hint.
   - **Label, confidence and composite**, plus the confidence parts (coverage, completeness, agreement, freshness).
   - **Each block** (fundamentals, governance, valuation): its score, completeness, and every evidence line (`text`). Mark lines with `points: null` as informational.
   - **Governance vetoes**, if any. They block BUY/ACCUMULATE.
   - **Valuation:** current multiples and the intrinsic value range with **all its assumptions** (growth used, discount rate, terminal growth, years). Say plainly that it is a model, not a fact.
   - **Timing** (technicals): observations and advice. Timing never changes the label.
   - **Triggers and thesis status**, if the stock is held.
   - **Outside cross-check** (`external_checks`): TradingView's latest annual revenue and PAT against the stored facts, as `match`, `mismatch` (with fiscal year and difference %) or `period_unclear`, with `checked_at`. Present it as a data-quality note. It never changes the label.
     - If the list is empty or older than 30 days, and `python3 tools/isa.py setup-status` shows `ready.tradingview`, refresh it with `python3 tools/isa.py tradingview --no-prices $symbol` and run `analyze` again.
     - If the `tradingview` add-on is on but has no token, mention that `apify-token set`, run in the user's own terminal, enables this. Never ask for the token in chat.
   - **Tax lots** for this stock: term today, days to long-term, estimated tax if sold.
3. Say which inputs are missing and how to add them.
4. End with "Not investment or tax advice."
