# Backtest: BTCUSDT, ETHUSDT · profile `deep_sweep`

## In plain words

**Deep Sweep**: **Lost money.** Tested on BTC, ETH, 2024-01-01 to 2024-12-31 (Bybit trades).

- **Trades:** 73, and 34% of them were winners.
- **Result:** −$2,603 on a $25,000 test account (−10.4%), about −$36 per trade (−0.30R).
- **Worst drop along the way:** 12.2%.
- **Luck?** Not bad luck: even the most hopeful estimate is a loss.
- **What to do:** Don't trade it with real money.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2024-01-01 → 2024-12-31 (Cairo sessions) · **Generated:** 2026-12-16 08:34 UTC

## Verdict: NO EDGE OUT OF SAMPLE

Out-of-sample expectancy -0.298R over 73 trades. Do not trade this live.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.3, R:R ≥ 1.0, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 73 | 34% | 1.05 | -1.00 | -0.298 | 0.53 | -2,603.14 | -10.4% | 12.2% | -2.10 | -2.41 | 11.1 |

Skipped by portfolio rules: cooldown after a stop-out: 185, already in a trade on the symbol: 1783, daily loss limit: 20, max trades per day: 7

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 0 | 2024-01-01 | 2024-01-01 → 2024-04-01 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 14 | -0.873 |
| 1 | 2024-01-01 | 2024-04-01 → 2024-07-02 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 19 | -0.190 |
| 2 | 2024-01-01 | 2024-07-02 → 2024-10-01 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 17 | -0.304 |
| 3 | 2024-01-01 | 2024-10-01 → 2024-12-31 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 23 | -0.033 |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 73 | 34% | 1.05 | -1.00 | -0.298 | 0.53 | -2,603.14 | -10.4% | 12.2% | -2.10 | -2.41 | 11.1 |

95% bootstrap interval for OOS expectancy: -0.534R to -0.064R

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.3, R:R ≥ 1.0 → -0.298R over 73 trades.

## Warnings

- Thresholds were fixed in advance (nothing tuned), so the whole period is out-of-sample. Do not change them after seeing this result.
- No options (GEX) history for this period, so the gamma component was missing (its weight was redistributed). The app records GEX from now on; backtests of recorded days will include it.
- No order-book history for this period, so iceberg confirmation of absorption is absent (it is used live). The app records icebergs from now on.

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D+7D | 37 | 30% | -0.367 | 0.48 |
| 3D | 36 | 39% | -0.227 | 0.63 |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| follow_through reclaimed | 73 | 34% | -0.298 | 0.55 |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| undetermined | 42 | 38% | -0.270 | 0.56 |
| responsive | 31 | 29% | -0.336 | 0.53 |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| none | 64 | 31% | -0.338 | 0.51 |
| confirmed | 8 | 62% | +0.106 | 1.28 |
| pending | 1 | 0% | -1.000 | 0.00 |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| low | 71 | 34% | -0.330 | 0.50 |
| high | 2 | 50% | +0.838 | 2.68 |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| no | 68 | 32% | -0.338 | 0.50 |
| yes | 5 | 60% | +0.243 | 1.61 |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| neutral_center | 38 | 32% | -0.385 | 0.44 |
| normal_variation | 10 | 20% | -0.703 | 0.12 |
| neutral_extreme | 10 | 40% | +0.057 | 1.09 |
| double_distribution_trend | 7 | 57% | +0.203 | 1.47 |
| non_trend | 5 | 20% | -0.592 | 0.26 |
| normal | 2 | 50% | +0.100 | 1.20 |
| trend | 1 | 100% | +0.688 | n/a |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| balance | 47 | 32% | -0.380 | 0.44 |
| imbalance_up | 26 | 38% | -0.150 | 0.76 |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 73 | 34% | -0.298 | 0.55 |

## Method

- Data: Bybit USDT perpetual public trades (public.bybit.com, the bot's exchange) (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 1118, ETHUSDT: 950.
- Prints replayed (incl. warm-up): BTCUSDT: 234,653,902, ETHUSDT: 168,096,529.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
