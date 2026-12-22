# Scoring rubric (what the engine does)

**Blocks.** Each block scores from −2 to +2. A block's score is the mean of its scored evidence lines. Its completeness is the share of expected inputs that were present.

| Block | Weight | Status |
|---|---|---|
| Fundamentals (c) | 0.30 | built |
| Governance (d) | 0.20 | built; a red flag vetoes BUY/ACCUMULATE |
| Valuation (e) | 0.20 | built |
| Macro (a) | 0.10 | built from Kite index and India VIX data plus holdings breadth. **Counts only when a company block has data**; market data alone never makes a label |
| Sector (b), Events (g) | 0.10 each | not built yet |
| Technicals (f) | 0 | timing advice only |

**Composite.** The weighted mean over blocks with at least 30% completeness. If no block reaches that, the label is INSUFFICIENT_DATA.

**Label.**

| Composite | Label |
|---|---|
| ≥ 1.0 | BUY |
| ≥ 0.4 | ACCUMULATE |
| > −0.4 | HOLD |
| > −1.0 | TRIM |
| otherwise | SELL |

**Evidence gate.** BUY and ACCUMULATE need fundamentals, governance and valuation, each at 30% completeness or more (`[evidence_gate]` in `config/weights.toml`). If one is short, the label is HOLD and a note names the missing blocks. TRIM and SELL are not gated.

**Missing debt is unknown, not zero.** Without a debt figure, debt/equity, ROCE and EV/EBITDA are left out, which lowers completeness.

**Splits and bonuses.** Per-share figures and prices are put on today's share basis using recorded actions. If the share count jumps 1.4× or more without matching new equity and no action is recorded, EPS growth, dilution, PEG and P/E history across the jump are not scored. Tell the user to check the company's notice, then `isa.py corporate-action add`.

**Banks, NBFCs and housing finance.** A lender is recognised from its industry or name (sector Financial Services or not set), or because bad-loan figures are stored. It is scored on loan, profit and EPS growth, ROE, `roa_pct`, `nim_pct`, `gnpa_pct`, `nnpa_pct`, `gnpa_change`, `car_pct` and `cost_to_income_pct`. Debt/equity, ROCE, cash conversion, EV/EBITDA and the DCF are not used. Fix a wrong classification with `isa.py security SYM --sector ... --industry ...`.

**Confidence (0–100)** = coverage × completeness × agreement × freshness.
- **Coverage:** the share of all block weight that had data. It is at most 0.7 until the Phase 2 blocks exist.
- **Agreement:** the share of blocks pointing the same way as the composite.
- **Freshness:** 0.7 if there is no filing in about 15 months; 0.8 if the price is more than 7 days old.

**ETF label.** Holdings that INDmoney tags as gold, silver or liquid, or whose name contains ETF or BeES, are labelled `ETF`. Company scoring does not apply to them.

**Monitoring flags** (review prompts, not signals; thresholds in the `[monitor]` table of `config/thresholds.toml`):

| Flag | When it appears |
|---|---|
| `weak_trend` | Below the 200-DMA and trailing the broad index by 10 or more points over 6 months |
| `deep_drawdown` | 25% or more below the 52-week high |
| `volume_spike` | 20-day volume at least 2× the 100-day average |
| `loss_from_cost` | Down 20% or more from your average cost |

**Sell triggers (held stocks only):**

| Trigger | Effect |
|---|---|
| `thesis_broken` | A user-written condition failed. Label becomes SELL. |
| `loss_with_weakening_fundamentals` | Down ≥ 20% AND the fundamentals score fell by ≥ 1.0 against about 182 days earlier. Label becomes SELL. |
| `valuation_stretch` | Price more than 30% above the upper intrinsic value. Label becomes at least TRIM. |
| `loss_watch` | Down ≥ 20% but fundamentals are intact. Information only; a loss alone never sells. |
| `thesis_unchecked` | A thesis metric has no data yet. |

**Fundamentals evidence keys** (usable in thesis conditions; percentages are plain numbers):
- Growth: `revenue_cagr_5y`, `revenue_cagr_3y`, `pat_cagr_*`, `eps_cagr_*`
- Returns: `roe`, `roce`, `ebitda_margin`
- Balance sheet: `debt_to_equity`, `interest_coverage`
- Cash: `cash_conversion`, `fcf_positive_years`, `working_capital_days`, `dividend_payout`

**Governance keys:** `promoter_pledge_pct`, `promoter_change_1y`, `auditor_qualified`, `auditor_resigned`, `rpt_pct_revenue`, `share_dilution_cagr`, `institutional_change_1y`.

**Valuation keys:** `pe_percentile`, `pb_percentile`, `ev_ebitda_percentile`, `pe_vs_peers`, `peg`, `price_vs_intrinsic`.
