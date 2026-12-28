# Long Ledger

A private portfolio, tax-lot and risk tracker for long-term investors in Indian equities (NSE/BSE). It runs on your own computer, reads your brokers without ever placing an order, and shows the evidence behind every number.

- **All your brokers in one place:** Zerodha Kite, INDmoney, 5paisa, or any broker's CSV, with double counting removed.
- **Tax lots:** FIFO per demat, STCG and LTCG, loss set-off and carry-forward, the date each lot turns long-term, and what waiting would save.
- **Risk:** limits per stock, sector and asset class, plus flags for weak trends, deep falls and big losses.
- **Company analysis (optional):** once you add company data, rule-based scores for fundamentals, governance and valuation, including separate rules for banks and NBFCs.

[Claude Code](https://claude.com/claude-code) fetches records, reads filings and explains results. A plain Python core computes every number, so the same data always gives the same answer.

> **Personal use only. Not investment or tax advice.** Scores and labels are mechanical rules, not recommendations, and nobody has shown that they beat an index. Sharing them with others can require SEBI registration.

## Try it in a minute

You need Python 3.12 or newer. There is nothing to install, and no account is needed.

```bash
git clone https://github.com/logsv/long-ledger && cd long-ledger
python3 tools/isa.py demo                 # a made-up portfolio with a report
python3 tools/dashboard.py --demo         # the same portfolio in your browser
```

## Use it with your own portfolio

```bash
python3 tools/isa.py init
cp config/local.example.toml config/local.toml      # your limits (git-ignored)
cp CLAUDE.local.example.md CLAUDE.local.md          # your profile (git-ignored)
```

Then pick a way to load data:

| You have | Do this |
|---|---|
| Zerodha or INDmoney | Open the folder in Claude Code, sign in through `/mcp`, run `/sync` |
| 5paisa (macOS) | `python3 tools/isa.py fivepaisa setup`, then `fivepaisa login`, then `/sync` |
| Another broker | Export CSV files and import them as below |

```bash
python3 tools/isa.py import-holdings --source manual --file holdings.csv   # symbol, quantity, average_price, last_price
python3 tools/isa.py import-trades --source manual --file trades.csv       # symbol, trade_type, quantity, price, trade_date
```

Common column names from brokers are recognised; see [data formats](docs/DATA_FORMATS.md). After that, `/daily` is the one command for each morning. All the others are in [Commands](docs/COMMANDS.md).

## What works where

| | macOS | Linux, Windows |
|---|---|---|
| Core, dashboard, reports, CSV imports, Kite and INDmoney | Yes | Expected to work; Linux runs the tests in CI, Windows is untested |
| 5paisa and the Apify add-ons (secrets in the Keychain) | Yes | No |

## Safety

- **It cannot place orders.** Order tools are denied, the code has no order calls, and a [safety guard](tools/security_guards.py) checks this on every push.
- **Your data stays with you.** Your records are plain CSV and JSON files on your computer, git-ignored with your imports, reports and settings. The dashboard listens on 127.0.0.1 only. What you ask Claude to read is processed by Claude, and `/research` searches the web by company name.
- **Optional add-ons are off by default.** Read the note in `config/thresholds.toml` before turning one on.

More in [SECURITY.md](SECURITY.md).

## Learn more

- **[Commands](docs/COMMANDS.md): every command, when to use it, and fixes for common errors**
- [Full guide](docs/GUIDE.md): setup steps, data sources and screens
- [Architecture](docs/ARCHITECTURE.md) and [data formats](docs/DATA_FORMATS.md)
- [Contributing](CONTRIBUTING.md) and [changelog](CHANGELOG.md)

MIT licensed.
