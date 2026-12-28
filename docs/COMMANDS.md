# Commands

Every command in Long Ledger, what it does, and when to use it. No command can place, change or cancel an order.

- [Which command do I need?](#which-command-do-i-need)
- [Two kinds of command](#two-kinds-of-command)
- [First-time setup](#first-time-setup)
- [Everyday routine](#everyday-routine)
- [Slash commands](#slash-commands)
- [Terminal commands](#terminal-commands)
- [Labels and words](#labels-and-words)
- [When something goes wrong](#when-something-goes-wrong)

## Which command do I need?

| I want to... | In Claude Code | In a terminal |
|---|---|---|
| Do the whole morning routine | `/daily` | |
| Update holdings, trades and prices | `/sync` | `fivepaisa sync` (5paisa only) |
| See labels, limits and flags | `/portfolio` | `portfolio --no-record` |
| Look closely at one stock | `/analyze DEMOPUMP` | `analyze DEMOPUMP --no-record` |
| Decide what to sell or trim | `/sell-review` | `sell-check` |
| Check tax before selling | `/sell-review` | `tax` |
| Load a tradebook or other download | `/import` | `import-trades --source kite --file <file>` |
| Add company data | `/research` | |
| Write down why I own a stock | `/thesis DEMOPUMP` | `thesis add ...` |
| Browse everything with filters | `/dashboard` | `python3 tools/dashboard.py` |
| Get an HTML report | `/report` | `report` |

Terminal entries are short for `python3 tools/isa.py <command>`, run from the project folder. `DEMOPUMP` is a made-up symbol; use your own.

## Two kinds of command

| | Slash commands | Terminal commands |
|---|---|---|
| Looks like | `/portfolio` | `python3 tools/isa.py portfolio` |
| Where | The Claude Code prompt | Any terminal, in the project folder |
| You get | An explanation in plain words | JSON |
| Uses Claude tokens | Yes | No |

Both use the same Python core, so the numbers are the same. If you are short of Claude tokens, use the terminal commands.

**Two commands need your own terminal window:** `fivepaisa setup` and `apify-token set`. They ask for secrets at a prompt, so they don't work with Claude Code's `!` prefix. Never paste keys, passwords, PINs or TOTP codes into the chat.

## First-time setup

1. Create the ledger:
   ```bash
   python3 tools/isa.py init
   ```
2. **Kite and INDmoney:** type `/mcp` in Claude Code and sign in on each broker's own page.
3. **5paisa** (macOS), in your own terminal:
   ```bash
   python3 tools/isa.py fivepaisa setup     # once
   python3 tools/isa.py fivepaisa login     # every day you sync
   ```
   Setup asks for four values. 5paisa's API page uses slightly different names:

   | Setup asks for | On 5paisa |
   |---|---|
   | `FIVEPAISA_USER_KEY` | **API Key**, under the app name |
   | `FIVEPAISA_USER_ID` | **User ID** |
   | `FIVEPAISA_CLIENT_CODE` | Your client code, in your 5paisa profile |
   | Encryption key (hidden) | **Encryption Key**; use the copy icon, because the box cuts it off |

   App Name, App Source and User Password are not needed.
4. Check that nothing is missing:
   ```bash
   python3 tools/isa.py setup-status
   ```
5. Load your data: `/sync`, then put your old tradebooks in `data/imports/` and run `/import`.

## Everyday routine

1. Sign in: `/mcp` for Kite and INDmoney, `fivepaisa login` for 5paisa.
2. Run `/daily`. It syncs, scores every stock and tells you what changed.
3. Only if something needs attention: `/analyze SYMBOL` or `/sell-review`.

Sync on every day you trade. Kite and 5paisa only return the current day's trades; if you miss a day, download the tradebook and run `/import`.

Labels change only when prices, trades or company data change, so running `/portfolio` twice in a row gives the same result.

## Slash commands

`[ ]` means optional and `|` means choose one. **Usage** is a rough guide to how many Claude tokens a command needs.

### Data in

| Command | What it does | Usage |
|---|---|---|
| `/sync` | Gets holdings, today's trades, prices, indices and India VIX from Kite, INDmoney and 5paisa | High when many days of prices are missing |
| `/sync kite\|indmoney\|5paisa` | The same, for one broker | Lower |
| `/import [file or folder]` | Loads files you put in `data/imports/`: tradebooks, statements, prices, company data, PDFs. Loading a trade file twice is safe | Low; high for PDFs |
| `/research` | Shows which stocks lack company data and asks what to fetch. Starts nothing until you choose | Low |
| `/research new\|incomplete\|stale [--top N] [--range A-B]` | Fetches company data: `new` = never researched, `incomplete` = failed or partial, `stale` = a newer report is due | **Very high.** Start with `--top 5` |
| `/research DEMOPUMP "Demo Motors"` | Fetches named stocks | High per stock |
| `/verify [SYMBOLS]` | Checks pending facts against a different website; only matches are confirmed | High |

### Understand your portfolio

| Command | What it does | Usage |
|---|---|---|
| `/daily [kite\|indmoney\|5paisa]` | Sign-in check, sync, then a short summary of what changed | Same as `/sync` |
| `/daily --no-sync` | The summary only, from stored data | Low |
| `/portfolio` | Labels, confidence, limits, flags and tax waits for every holding and watchlist stock | Medium |
| `/analyze SYMBOL` | Everything behind one stock's label | Low |
| `/sell-review [SYMBOLS]` | Four checks (fundamentals, trend, future, governance) and the tax effect for holdings worth a review | Medium |
| `/thesis SYMBOL` | Writes or reviews 2-3 measurable reasons for owning a stock. Without them, the "future" check has no data | Low |

### View and remember

| Command | What it does | Usage |
|---|---|---|
| `/dashboard [start\|status\|stop] [--demo]` | Local dashboard at http://127.0.0.1:8770 | Low |
| `/report [output path]` | Writes the HTML report, by default to `data/reports/` | Low |
| `/memory [recall\|save\|note "<text>"\|setup]` | Decisions, status, open items and lessons, kept in `data/memory/` | Low |
| `/notion-sync [SYMBOLS] [--limit N] [--all]` | Optional: copies changed stock analysis and project memory to your private Notion page, and brings your notes back. Never sends quantities, values, trades or tax | Medium |

## Terminal commands

Run each as `python3 tools/isa.py <command>`. Add `--help` to see every option, for example `python3 tools/isa.py portfolio --help`.

### Portfolio, tax and decisions

| Command | What it does |
|---|---|
| `daily [--no-record]` | What changed: value, labels, flags, limits, tax dates |
| `portfolio [--no-record]` | Scores every stock |
| `analyze SYMBOL [--no-record]` | Full breakdown of one stock |
| `sell-check [SYMBOLS] [--history]` | The four sell checks; `--history` adds 12 quarters of scores |
| `tax` | Every tax lot, long-term dates, tax so far this year |
| `market` | Market regime, indices, India VIX, sector rotation |
| `scorecard [SYMBOLS] [--compact]` | Valuation, quality, growth, safety and your yearly return |
| `report [--out FILE] [--no-record]` | HTML report |
| `backtest [--start DATE] [--end DATE] [--rows]` | What prices did after past labels. Not proof that the labels work |
| `decision SYMBOL bought\|sold\|trimmed\|added\|held\|ignored\|other [--note "why"]` | Records what you decided. It does not place an order |
| `thesis add SYMBOL METRIC '>=' NUMBER [--note "why"]` | Adds a condition; keep the quotes around the sign. Also `thesis list` and `thesis retire --id ID` |
| `watch add\|remove\|list [SYMBOL]` | Your watchlist |

`--no-record` shows the result without storing today's signals. `--as-of YYYY-MM-DD` works on most of these to look at a past date.

### Loading files

| Command | Use it for |
|---|---|
| `import-trades --source kite\|fivepaisa\|indmoney\|manual --file FILE` | Kite tradebook, 5paisa Trade Listing, or your own CSV |
| `import-holdings --source kite\|fivepaisa\|indmoney\|manual --file FILE` | A holdings list |
| `import-5paisa-statement --file FILE` | 5paisa EQUITY Transaction statement: splits, transfers, demergers. Load the Trade Listing first |
| `import-indmoney-tax --file FILE` | INDmoney consolidated tax report: shares already sold |
| `import-prices --symbol SYMBOL --source manual --file FILE [--index]` | Daily prices; `--index` for an index |
| `import-securities --file FILE` | Names, ISINs, sectors |
| `import-classification --file FILE [--map FILE]` | Asset class and market cap from INDmoney |
| `import-facts --source NAME --file FILE` | Company figures you already have |
| `security SYMBOL [--sector S] [--industry I] [--name N] [--isin I]` | Fixes one stock's details |
| `corporate-action suspected` | Lists likely splits or bonuses that aren't recorded |
| `corporate-action add SYMBOL --ex-date DATE --kind split\|bonus --ratio N` | Records one. Ratio is new shares per old share: 2 for a 1:1 bonus. Also `list` and `remove --id ID` |

Put quotes around file names with spaces. File layouts are in [data formats](DATA_FORMATS.md).

**Example:** load a new Kite tradebook, then check that share counts match:

```bash
python3 tools/isa.py import-trades --source kite --file "data/imports/tradebook-FY2026-27.csv"
python3 tools/isa.py portfolio --no-record      # look under "reconciliation"
```

### Brokers and setup

| Command | What it does |
|---|---|
| `init` | Creates the ledger folder |
| `setup-status` | What is set up and what is missing; never shows secrets |
| `fivepaisa setup` | Stores your 5paisa details (own terminal only) |
| `fivepaisa login [--no-browser]` | Opens 5paisa's sign-in page |
| `fivepaisa status` | Whether you are signed in, and until when |
| `fivepaisa sync [--no-prices]` | Gets 5paisa holdings, today's trades and prices |
| `fivepaisa trades` | Shows today's 5paisa trades as 5paisa sends them; stores nothing |
| `fivepaisa token` | Finishes a `--no-browser` login (own terminal only) |
| `fivepaisa logout` | Ends the session |
| `demo` | Builds a made-up portfolio to try things on |
| `migrate-files [--from FILE]` | Once only: moves an old `data/isa.db` into ledger files |

### Company data

`/research`, `/verify` and `/import` run most of these for you.

| Command | What it does |
|---|---|
| `coverage` | How much company data each holding has |
| `research-targets [--summary] [--only new\|incomplete\|stale\|current] [--top N] [--range A-B]` | What needs research. Fetches nothing |
| `research-log --list` | Results of past research |
| `pending-facts [--symbol SYMBOL]` | Figures not yet confirmed; scores ignore them |
| `check-facts [--symbol SYMBOL] [--source NAME]` | Looks for inconsistent figures |
| `confirm-facts IDS` or `confirm-facts --source NAME` | Confirms figures you have checked |
| `metrics` | Accepted metric names and units |
| `fetch-docs`, `import-doc-facts` | Used by `/research` to download company PDFs and store figures from them |
| `verify-targets`, `verify-facts` | Used by `/verify` |

**Optional add-ons**, off by default. Read the note in `config/thresholds.toml` before turning one on:

| Command | What it does |
|---|---|
| `apify-token set\|status\|delete` | Your Apify token, in the macOS Keychain (`set` in your own terminal) |
| `apify-fundamentals [SYMBOLS] [--top N] [--dry-run]` | Third-party company figures, stored as pending. `--dry-run` shows the estimated cost first |
| `tradingview [SYMBOLS] [--top N] [--dry-run] [--no-prices]` | Cross-checks stored figures and fills missing prices after the close |
| `cross-check [SYMBOL]` | Shows the last cross-check |

### Memory and audit

| Command | What it does |
|---|---|
| `memory show [--kind KIND]` | Shows project memory. Kinds: `status`, `decision`, `todo`, `lesson`, `log`, `stock` |
| `memory add --kind KIND "text"` | Adds an entry (`--symbol SYMBOL` for a stock note) |
| `memory replace\|remove\|done --kind KIND NUMBER` | Changes, removes or ticks off an entry; `replace` also takes the new text |
| `notion plan\|sent\|notes\|status` | Used by `/notion-sync` |
| `audit tail [-n N]` | The latest recorded actions |
| `audit verify` | Checks that the audit log is intact |

### Dashboard

```bash
python3 tools/dashboard.py                 # http://127.0.0.1:8770
python3 tools/dashboard.py --demo          # made-up portfolio
```

## Labels and words

Labels come from fixed rules in the code. They are not recommendations.

| Word | Meaning |
|---|---|
| **BUY**, **ACCUMULATE** | The evidence scores well; BUY is the stronger of the two |
| **HOLD** | No strong case either way, or a better score held back by a warning (such as a high promoter pledge) or missing data |
| **TRIM** | Weak scores, or a price well above the estimated value |
| **SELL** | The weakest scores, a broken thesis, or a big loss with weakening fundamentals |
| **INSUFFICIENT_DATA** | Not enough company data to score. It is not a bad rating |
| **Confidence** | How much evidence supports the label, out of 100. It tops out at about 80 for now |
| **Trigger** | A rule that can force TRIM or SELL |
| **Flag** | A prompt to look closer, such as a deep fall. Not a sell signal |
| **Reconciliation** | Differences between your broker's share count and your recorded trades |
| **Tax wait** | A lot that turns long-term soon, and what waiting could save |
| **Pending fact** | A company figure that isn't confirmed, so scores ignore it |

## When something goes wrong

| You see | Do this |
|---|---|
| Kite or INDmoney isn't connected | `/mcp`, then sign in |
| `set FIVEPAISA_USER_KEY ... in .env` | Run `fivepaisa setup` in your own terminal, then `fivepaisa login` |
| `run this in your own terminal` | Open a terminal window; the `!` prefix can't answer prompts |
| 5paisa `logged_in: false` | `fivepaisa login`; sessions end every day |
| Broker and lot quantities differ | Import the latest tradebook, then try `corporate-action suspected` |
| "buy dates are estimated" | Import older tradebooks |
| Many stocks show INSUFFICIENT_DATA | `/research new --top 5` |
| `your data is still in data/isa.db` | Run `migrate-files` once |

Not investment or tax advice.
