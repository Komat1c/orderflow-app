# orderflow-app

Scans crypto perpetuals for 3-day and 7-day lows, then uses Auction Market Theory and order
flow to judge whether each low is a reversal or a continuation, and passes the best setups
to a risk-managed execution bot.

**Status:** modules 1-9, the always-on runtime, the dashboard and the Android app are built.
Paper trading works end to end. Next: module 10 (backtesting and validation).

## The Android app (everything runs on the phone)

The APK embeds Python (Chaquopy) and runs the engine as a foreground service with a wake
lock. The dashboard is served by the engine on `127.0.0.1:8765` and shown in a WebView.

* **Install:** each push to `main` runs the tests and builds the APK on GitHub Actions. The
  APK is attached to a release called *Orderflow build N*. Open it on the phone and allow
  "install unknown apps" for your browser once.
* **First start:** allow notifications, allow "ignore battery optimisation", then wait 1-2
  minutes while about 22 days of 1-minute candles download. New trades are allowed only
  after 60 minutes of live order flow.
* **Settings (menu, top right):** demo data / paper / live, testnet (on by default), ask
  before every trade, Binance API key and secret, Telegram bot token and chat id, symbols.
  Live mode needs typing `LIVE`. Saving restarts the bot.
* **Dashboard:** Scanner (tap a symbol for the full analysis), Trades (open positions with a
  close button, 7-day history), P&L (30-day stats and equity curve), Control (kill switch,
  blocked symbols, events). Pending approvals appear at the top.
* **Telegram:** create a bot with @BotFather, send it a message, then open
  `https://api.telegram.org/bot<token>/getUpdates` to read your chat id.
* **Keep it alive:** leave battery optimisation off for the app, keep the phone charging,
  prefer Wi-Fi. If the phone dies, stops and targets stay on the exchange, and the engine
  reconciles with Binance when it starts again.
* **Security:** the API needs a random per-install token, because other apps on the phone
  can reach localhost. Keys stay in app-private storage and are passed to the engine as
  environment variables. Use a futures-only API key with withdrawals disabled.
  `android/debug.keystore` signs every build with the same key so updates install over each
  other; keep the repository **private**.

Run the same runtime on a PC: `python -m orderflow.runtime` (live data, paper) or
`python -m orderflow.runtime --feed synthetic` (offline demo). It prints the dashboard URL.

## Exchanges: Binance or Bybit, and the whole Bybit market

`runtime.venue` (app: Settings → Exchange) selects where market data comes from **and**
where orders go: `binance_usdm` or `bybit_linear`. Both brokers default to their testnet.

On Bybit the bot can scan **every USDT perpetual** (`screener.enabled`, app switch "scan
ALL"), in two stages, because a phone cannot stream live order flow for hundreds of
contracts:

1. **Screen** (every 15 min): all trading USDT perps with at least $10M 24h turnover (top
   300 by turnover) are measured against their 3D/7D lows from hourly candles, one REST
   call each.
2. **Deep analysis**: the 6 closest (within 0.5 ATR of a low, or having swept it) get
   live trades + order book, 1m-candle warm-up, footprint, absorption, exhaustion, scoring
   and execution. Pinned symbols and symbols with an open trade or pending approval
   always stay; others are dropped 45 minutes after leaving the shortlist. A promoted
   symbol still needs 60 minutes of live order flow before it can trade.

The Control tab lists the screen (closest symbols first) and the current deep set.
Bybit klines have no taker-buy volume, so warm-up candles are split 50/50 (they never
feed the footprint, which uses live trades only). GEX applies to BTC and ETH on either
exchange. Live Bybit trading uses v5 conditional market orders for stops
(`triggerDirection`, mark-price trigger, reduce-only) and the private `order` /
`execution` streams; like the Binance broker it is tested against a mocked exchange
and **has not yet run against Bybit**, so use the testnet first. Note that testnet
prices differ from the real market, which the signals are computed from.

## Backtesting (module 10)

**From the phone:** GitHub app or website → the repository → *Actions* → *Backtest* →
*Run workflow*. Choose the symbols (any Binance USD-M perpetual) and how many days. When it
finishes (roughly 20–90 minutes, depending on how many days and symbols), open
`reports/LATEST.md` in the repository; every run also keeps its own folder under `reports/`.

**On a computer:**

```bash
python -m orderflow.backtest --symbols BTCUSDT,ETHUSDT --days 60 --download --jobs 4
python -m orderflow.backtest --source bybit ...   # Bybit's own trades (the bot's exchange)
python -m orderflow.backtest --demo        # synthetic, offline: checks the pipeline only
```

How it works:

1. Daily trade files are downloaded one day at a time: Binance `aggTrades` from
   data.binance.vision, or Bybit's trade files from public.bybit.com (`--source bybit`).
   Prints at the same price and aggressor side are merged per second (`backtest.compression_ms`),
   cached as small files, and the raw archive is deleted. Long periods are replayed in chunks
   of `backtest.chunk_days` (on GitHub, on several machines at once); each chunk starts with
   the full history the analysis keeps, so chunking does not change any result.
2. Every 5-minute bar runs the **same code as the live bot**: scanner, auction context,
   volume nodes, footprint, absorption, exhaustion and scoring. Every setup with score ≥
   `backtest.study_min_score` and R:R ≥ `study_min_rr` that passes the hard vetoes is
   simulated tick by tick, using the paper-broker cost model: slippage, taker/maker fees,
   limit targets only when traded through, and breakeven after target 1.
3. The portfolio rules of the live risk engine are then applied in time order: % risk per
   trade on current equity, max open, max per day, daily loss limit, one trade per symbol.
4. **Walk-forward:** the period is cut into `backtest.folds` folds. For each fold, the best
   (min_score, min_rr) pair is chosen on the earlier data only and then applied to that fold.
   The joined test folds are the out-of-sample result, shown next to the hindsight-best one.
5. The report gives a verdict based on the out-of-sample trades and a bootstrap 95%
   interval: *not enough evidence*, *no edge*, *positive but not significant*, or *positive
   edge*. It also has warnings, breakdowns by setup type, an equity curve and CSVs of every
   trade.

What the backtest cannot see: order-book history (so no iceberg confirmation) and Deribit
GEX history (the gamma component is left out and its weight redistributed). Both are used live;
the app records them, and backtests of recorded days include them.

**Strategy search** (`python -m orderflow.search`, Backtest tab → Strategy search): a
discovery and parameter-optimization engine on recorded order-flow setups.

1. *Record once* (Actions → Strategy search → mode `record`): one tick replay of BTC and ETH
   (2023–2025, Bybit trades) saves every setup the scanner saw (all score components, sweep,
   auction context, turn confirmations, the bot's own stop/targets), 15-second price paths with
   traded value, and the tick simulator's results; stored as assets of the `setups-v1` release.
2. *Search* (mode `search`): six strategy families (sweep reclaim, confirmed turn, absorption,
   value reclaim, maker reversal, trend aligned; 4–7 tunables each, ranges in
   `config/search/orderflow.yaml`) go through a three-stage funnel: Latin hypercube + Optuna TPE
   inside each walk-forward training window (statistics fitted there only, embargo, purge),
   frozen out-of-sample portfolio validation (shared equity and margin, funding, correlated
   cluster caps, Deflated Sharpe Ratio over every trial), then plateau, 1.5x/2x cost and 1-bar
   delay stress, Monte Carlo, regime attribution, a correlation filter and ONE evaluation on the
   locked holdout vault (the most recent 18 %, logged in `reports/search/vault_audit.json`).
   Outputs: `trials.csv`/`.parquet`, `leaderboard.json`, the report, `survivors/*.json`.

Execution is conservative: entries on the bar after the signal, taker fills pay half-spread and
volatility-scaled slippage, post-only limits fill only when traded through, stop before target
inside a bar. `tests/search` holds the look-ahead mutation tests (search and replay), hand-checked
accounting tests and the zero-edge null test; `--synthetic SEED` runs the whole funnel on
bundled synthetic data (`--edge` plants an edge as a positive control).

**Demo vs backtest** (Backtest tab): the app sends its closed trades of the last days and
GitHub replays the same coins, days and strategies on Bybit's trades with the app's own
settings, then matches them trade by trade (entry price, exit, R). A systematic gap shows
where the backtest is too optimistic.

## Why there is no pydantic

pydantic's core is a compiled Rust extension that does not package reliably for Android, so
config validation uses a small pure-Python equivalent (`src/orderflow/core/schema.py`) with
the same behaviour. Every dependency is pure Python.

## What exists so far

| Path | Purpose |
|---|---|
| `config/settings.yaml` | Every threshold. Secrets live in environment variables only. |
| `src/orderflow/core/models.py` | `Instrument`, `Trade`, `BookUpdate`, `Bar` (UTC, Decimal, aggressor side) |
| `src/orderflow/core/sessions.py` | Cairo-day session calendar (DST-safe: 23h/25h days) |
| `src/orderflow/core/orderbook.py` | L2 book + Binance/Bybit sequence synchronizers |
| `src/orderflow/core/bus.py` | Async pub/sub with per-subscriber bounded queues |
| `src/orderflow/adapters/` | Binance USD-M (live), Bybit linear (parsers + stream), historical CSV/ZIP loader |
| `src/orderflow/pipeline/` | Bar builder (with delta) and the live pipeline runner |
| `src/orderflow/storage/` | TimescaleDB schema and idempotent batch writer |
| `src/orderflow/modules/scanner.py` | **Module 1:** 3D/7D lows, at-low, sweep and follow-through, RVOL |
| `src/orderflow/modules/profile.py` | Volume and TPO profiles, POC, value area |
| `src/orderflow/modules/amt.py` | **Module 2:** IB, tails, single prints, poor highs/lows, day and opening type, balance or imbalance, acceptance or rejection at the low |
| `src/orderflow/modules/volume_nodes.py` | **Module 3:** HVNs, LVNs, naked POCs, nearest levels above/below price |
| `src/orderflow/modules/footprint.py` | **Module 4:** footprint bars, delta/CVD, divergence, stacked imbalances, unfinished auctions, large orders |
| `src/orderflow/modules/absorption.py` | **Module 5:** absorption at lows and highs, live iceberg detection from L2 |
| `src/orderflow/modules/exhaustion.py` | **Module 6:** 0-1 exhaustion score at lows (and highs) |
| `src/orderflow/modules/gex.py` | **Module 7:** Deribit gamma exposure for BTC/ETH: regime, zero-gamma flip, call/put walls |
| `src/orderflow/adapters/deribit.py` | Deribit options chain (public REST) |
| `src/orderflow/tools/gex_snapshot.py` | CLI: print current GEX, save snapshots for later backtests |
| `src/orderflow/modules/scoring.py` | **Module 8:** weighted score, vetoes, entry/stop/targets, R:R after costs, decision log |
| `src/orderflow/execution/` | **Module 9:** engine (brackets, partial fills, breakeven, kill switch, reconciliation), risk gates and sizing, paper broker, live Binance broker, SQLite state |
| `src/orderflow/tools/paper_replay.py` | CLI: paper-trade a replayed trade stream through modules 1-9 |
| `src/orderflow/runtime/` | Always-on runtime: feeds (Binance with candle warm-up, synthetic demo), scan scheduler, approvals, Telegram, local API, dashboard |
| `src/orderflow/backtest/` | **Module 10:** backtest on real Binance aggTrades: tick-by-tick bracket simulation, portfolio risk rules, walk-forward, report |
| `.github/workflows/backtest.yml` | Runs a backtest on GitHub and commits the report to `reports/` |
| `android/` | Android app (Kotlin + Chaquopy): foreground service, WebView, settings |
| `.github/workflows/android.yml` | CI: tests, APK build, release |
| `config/news_calendar.yaml` | High-impact events that block new trades (you maintain it) |
| `src/orderflow/pipeline/replay.py` | Turns a trade stream into module inputs (same code for backtest and live) |
| `src/orderflow/tools/scan_history.py` | CLI: run modules 1 and 2 on historical files or a synthetic demo |
| `src/orderflow/sim/synthetic.py` | Deterministic synthetic trades for tests and demos only |

## Key conventions

* **Session day:** 00:00 Africa/Cairo by default (`session.timezone`, `session.start_time`).
  Egypt observes DST, so the session starts at 22:00 UTC in winter and 21:00 UTC in summer.
* **Bars:** by default, each bar starts at the session start, so no bar spans two Cairo days
  (`bars.align: session`). Set `align: utc` for UTC-aligned bars.
* **Aggressor side** comes straight from the exchange (Binance `m` flag, Bybit `S` field).
* **Mode** defaults to `paper`. `live` is rejected unless `ORDERFLOW_ALLOW_LIVE=yes` is set too.
* **Risk:** the config is rejected if `risk_per_trade_pct` exceeds `risk_per_trade_ceiling_pct`.

## How modules 1 and 2 decide

* **Reference low** = lowest low of the last 3 (or 7) *completed* Cairo sessions.
* **At low** = last price within 0.15 x ATR of it. **Swept** = today traded below it.
* **Follow-through** = extension of at least 0.25 x ATR below the low, or 3 consecutive 5m closes
  below it. Reclaim (back above the low) is reported separately, so a failed auction
  (`no_follow_through` + reclaimed) is distinguishable from a trap after follow-through.
* **Value** for each window is the composite of the same completed sessions. Today's price is
  located against it (below, inside or above value).
* **Responsive vs initiative at the low:** after the probe, if fewer than 2 thirty-minute
  periods close below the low and price is back above it, the probe is *responsive*
  (rejected). If at least 2 periods close below it and price is still below, the market is
  *initiative* (accepting lower prices). Anything else is *undetermined*.
* **Balance vs imbalance:** balance if at least 60% of consecutive session value areas
  overlap by 50% or more; otherwise the value-area shift gives `imbalance_up` or `imbalance_down`.
* **Day and opening types** follow Dalton's definitions, implemented as explicit heuristics
  with every threshold in `settings.yaml`. Crypto has no exchange open, so the "open" is the
  Cairo session start; set `amt.opening.anchor_time: "16:30"` to classify the US cash open instead.

* **Volume nodes (module 3):** the composite profile is smoothed (3-row moving average), then
  peaks and valleys are kept only if they stand out by at least 15% of the profile's peak
  (topographic prominence). HVN = peak with at least 1.2 x mean row volume (a target);
  LVN = valley at most 0.6 x mean, not at the profile edges (an invalidation level).
* **Naked POCs:** a prior session's POC (last 20 sessions) that no later session has traded
  back to. These are reported as targets with their age in sessions.

* **Footprint (module 4):** 5m bars of bid (aggressive sell) and ask (aggressive buy) volume
  per level. Level height = 0.2% of daily ATR, reset each session (about $4 for BTC).
  Imbalances are diagonal (ask at a level vs bid one level below) at 300%, stacked when
  3+ in a row; levels whose partner is outside the bar are not compared. Unfinished
  auction = bid and ask both printed at the bar's extreme. Large market order = aggTrade
  at least 10x the EWMA trade size and at least $50k. Delta divergence compares the last
  two swing lows (highs) in a 4h window against CVD anchored at the window start.

* **Absorption (module 5):** at a level within 2 levels of a bar's low, aggressive selling
  of at least 3x the average level volume (previous 48 bars) and at least 65% one-sided, with
  price not trading more than 1 level lower in that bar and the next 2. Status is
  `confirmed`, `pending` or `broken` (sellers got through, which counts against a long).
  Mirror logic at highs.
* **Icebergs (live only):** at the best bid/ask, at least 2x the largest displayed size has
  traded, the size refilled at least twice, and the level is still there. A refill is
  detected even inside one 100ms Binance diff (displayed size larger than what should be
  left after the trades). Historical replays have no L2, so this shows as unknown.

* **Exhaustion (module 6):** the push = bars in the last 2h that each made a new low. The last
  5 pushes are scored on fading aggressive selling, a small print at the extreme level,
  delta divergence (full credit for a CVD swing divergence, half credit for steadily
  improving bar delta) and narrowing bar ranges, weighted 0.3/0.2/0.3/0.2. With fewer than
  3 pushes only print and divergence are scored (flagged partial). A low older than 6 bars
  scores 0, because exhaustion is a timing signal.

* **Gamma exposure (module 7):** BTC and ETH only, from Deribit's free options chain, refreshed
  every 15 minutes. Black-76 gamma per option x open interest x price^2 x 1% gives dollars
  of dealer hedging per 1% move. Net positive = mean-reverting regime, negative =
  trend-amplifying, within 5% of gross = neutral. The zero-gamma flip comes from re-pricing
  the whole chain on a +/-15% spot grid. Levels are shifted from the Deribit index to the
  perp price.
  **The dealer side is an assumption** (default: dealers long calls, short puts, as in
  equity indices; set `gex.dealer_call_sign` / `dealer_put_sign`). Open interest does not
  reveal who holds what. Validate it with the per-regime backtest breakdown before trusting it.
  Deribit has no free history, so run `gex_snapshot --save` on a schedule to collect it.

* **Scoring (module 8):** eight 0-1 components (failed sweep 0.20, excess 0.05, absorption 0.15,
  exhaustion 0.15, divergence 0.10, value reclaim 0.15, gamma 0.10, LVN invalidation 0.10).
  Missing components (e.g. no GEX for SOL) are dropped and the rest renormalised; at least
  70% of the weight must be available. Score x 0.8 when value is migrating down. Trade needs
  score >= 0.6 **and** R:R >= 2 after 0.1% round-trip fees and 5 ticks of slippage per side.
  Hard rejections: price still below the low, initiative acceptance, stop wider than 0.6 ATR,
  no target. Stop: below the nearest LVN under the entry, else below today's low (+0.05 ATR
  buffer). Targets: composite POC/VAH, HVNs, naked POCs, GEX call wall; 50/30/20 split.
  Every decision, accepted or rejected, is appended to `logs/decisions.jsonl`.
  Longs only for now: a continuation short strategy would be a separate module.

* **Execution (module 9):** modes `backtest`/`paper`/`live`; default `paper`. Live needs
  `app.mode: live` **and** `ORDERFLOW_ALLOW_LIVE=yes`, and talks to the Binance **testnet**
  unless `execution.binance.use_testnet: false`. Entry is a market order; on every fill a
  reduce-only stop for the filled size is placed **on the exchange** (Binance algo-order API),
  then reduce-only limit targets (50/30/20). Target fills shrink the stop; after target 1
  the stop moves to breakeven. Stop rejected -> flatten; flatten rejected -> kill switch.
  Sizing: 0.5% of equity / risk per unit (stop + fees + slippage), floored to lots, capped at
  3x leverage; too small for the account -> refused. Gates: daily loss 2% (from exchange
  equity), 3 open, 6 per day, one per symbol, news blackout, kill switch, blocked symbols.
  On start-up and every 30 s the engine reconciles with the exchange: positions closed
  offline close the trade, missing stops/targets are re-placed, size mismatches are adopted,
  unexplained positions block the symbol (or flatten), stray orders with our prefix are
  cancelled. State lives in SQLite (`data/state.sqlite`).
  **The live broker has not been run against Binance yet** (tests use a mocked exchange):
  use the testnet first.

Every decision carries plain-English reasons, shown by the CLI.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest                        # 213 tests, no network or database needed
```

Run the live pipeline (needs internet access to Binance):

```bash
# Console only: logs closed bars with delta
python -m orderflow.pipeline.run --config config/settings.yaml --no-db

# With TimescaleDB (PC/server only: pip install -e ".[server]")
docker run -d --name tsdb -p 5432:5432 -e POSTGRES_PASSWORD=change_me timescale/timescaledb:latest-pg16
export TIMESCALE_DSN=postgresql://postgres:change_me@localhost:5432/postgres
python -m orderflow.pipeline.run --config config/settings.yaml
```

Run the scanner and auction context:

```bash
python -m orderflow.tools.scan_history --demo            # synthetic scenario, no data needed

# Real data: daily USD-M futures aggTrades ZIPs from data.binance.vision.
# Use at least ~22 days so ATR(14), the 7D window and RVOL have history.
python -m orderflow.tools.scan_history --symbol BTCUSDT data/BTCUSDT-aggTrades-2026-11-*.zip
python -m orderflow.tools.scan_history --symbol BTCUSDT --asof 2026-11-30T06:00:00Z data/*.zip
python -m orderflow.tools.scan_history --demo --json     # machine-readable output

python -m orderflow.tools.paper_replay --demo                 # full chain on synthetic data
python -m orderflow.tools.paper_replay --demo --min-score 0.4 # same, threshold lowered to exercise orders
python -m orderflow.tools.paper_replay --symbol BTCUSDT data/BTCUSDT-aggTrades-*.zip

python -m orderflow.tools.gex_snapshot --currency BTC     # live Deribit GEX (needs internet)
python -m orderflow.tools.gex_snapshot --currency BTC --save data/gex/BTC.json
```

## Known limitations

* The synthetic demo market is built to bounce off its lows, so any profit it shows is
  meaningless. It only proves the plumbing. Real evaluation is module 10 on real data.

* The websocket streaming loops have not yet been run against the live exchanges. The
  parsers and sequencing logic are unit-tested against the documented message formats.
  Check the Binance and Bybit endpoint URLs in `settings.yaml` against current docs.
* Bybit instrument metadata loading is not wired in yet (Binance first).
* Book persistence stores periodic top-N snapshots, not every diff.
* A backtest result is only as good as its out-of-sample section. Do not keep re-running
  with new thresholds on the same period until it looks good: that is curve fitting.
* Instrument metadata in `config/instruments.yaml` is for offline runs; verify it against
  Binance exchangeInfo.
