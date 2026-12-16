# Backtest: BTCUSDT, ETHUSDT · profile `confirmed_turn`

## In plain words

**Wait for the turn**: **Lost money.** Tested on BTC, ETH, 2024-01-01 to 2024-12-31 (Bybit trades).

- **Trades:** 72, and 38% of them were winners.
- **Result:** −$2,093 on a $25,000 test account (−8.4%), about −$29 per trade (−0.24R).
- **Worst drop along the way:** 10.8%.
- **Luck?** Somewhere between −0.48R and +0.02R per trade, so it could be break-even.
- **What to do:** Don't trade it with real money.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2024-01-01 → 2024-12-31 (Cairo sessions) · **Generated:** 2026-12-16 08:34 UTC

## Verdict: NO EDGE OUT OF SAMPLE

Out-of-sample expectancy -0.240R over 72 trades. Do not trade this live.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.3, R:R ≥ 1.0, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 72 | 38% | 1.03 | -1.00 | -0.240 | 0.60 | -2,093.33 | -8.4% | 10.8% | -1.85 | -2.28 | 13.8 |

Skipped by portfolio rules: already in a trade on the symbol: 1308, cooldown after a stop-out: 138, max trades per day: 66

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 0 | 2024-01-01 | 2024-01-01 → 2024-04-01 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 9 | -0.806 |
| 1 | 2024-01-01 | 2024-04-01 → 2024-07-02 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 21 | -0.323 |
| 2 | 2024-01-01 | 2024-07-02 → 2024-10-01 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 17 | -0.208 |
| 3 | 2024-01-01 | 2024-10-01 → 2024-12-31 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 25 | +0.012 |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 72 | 38% | 1.03 | -1.00 | -0.240 | 0.60 | -2,093.33 | -8.4% | 10.8% | -1.85 | -2.28 | 13.8 |

95% bootstrap interval for OOS expectancy: -0.478R to +0.022R

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.3, R:R ≥ 1.0 → -0.240R over 72 trades.

## Warnings

- Thresholds were fixed in advance (nothing tuned), so the whole period is out-of-sample. Do not change them after seeing this result.
- No options (GEX) history for this period, so the gamma component was missing (its weight was redistributed). The app records GEX from now on; backtests of recorded days will include it.
- No order-book history for this period, so iceberg confirmation of absorption is absent (it is used live). The app records icebergs from now on.

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D | 41 | 41% | -0.151 | 0.74 |
| 3D+7D | 31 | 32% | -0.358 | 0.47 |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| follow_through reclaimed | 54 | 41% | -0.200 | 0.66 |
| untested | 18 | 28% | -0.361 | 0.50 |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| undetermined | 38 | 37% | -0.322 | 0.49 |
| not_tested | 18 | 28% | -0.361 | 0.50 |
| responsive | 16 | 50% | +0.090 | 1.18 |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| none | 60 | 37% | -0.264 | 0.58 |
| confirmed | 11 | 45% | -0.038 | 0.93 |
| pending | 1 | 0% | -0.999 | 0.00 |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| low | 69 | 38% | -0.231 | 0.63 |
| high | 3 | 33% | -0.450 | 0.32 |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| no | 58 | 38% | -0.229 | 0.63 |
| yes | 14 | 36% | -0.285 | 0.56 |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| neutral_center | 29 | 34% | -0.303 | 0.54 |
| non_trend | 12 | 33% | -0.159 | 0.76 |
| neutral_extreme | 11 | 36% | -0.211 | 0.67 |
| normal_variation | 9 | 22% | -0.698 | 0.10 |
| double_distribution_trend | 7 | 71% | +0.278 | 1.97 |
| trend | 3 | 33% | -0.270 | 0.60 |
| normal | 1 | 100% | +0.884 | n/a |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| balance | 50 | 34% | -0.332 | 0.50 |
| imbalance_up | 22 | 45% | -0.031 | 0.94 |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 72 | 38% | -0.240 | 0.62 |

## Method

- Data: Bybit USDT perpetual public trades (public.bybit.com, the bot's exchange) (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 752, ETHUSDT: 832.
- Prints replayed (incl. warm-up): BTCUSDT: 234,653,902, ETHUSDT: 168,096,529.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
