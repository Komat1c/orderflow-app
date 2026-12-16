# Backtest: BTCUSDT, ETHUSDT, SOLUSDT

## In plain words

**Too few trades to tell whether it works.** Tested on BTC, ETH, SOL, 2026-09-16 to 2026-12-14.

- **Trades:** 19, and 37% of them were winners.
- **Result:** −$296 on a $25,000 test account (−1.2%), about −$16 per trade (−0.12R).
- **Worst drop along the way:** 3.6%.
- **What to do:** Test a longer period or more coins before drawing any conclusion.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2026-09-16 → 2026-12-14 (Cairo sessions) · **Generated:** 2026-12-15 16:06 UTC

## Verdict: NOT ENOUGH EVIDENCE

Only 19 out-of-sample trades (need at least 30). Test a longer period or more symbols before drawing any conclusion.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.6, R:R ≥ 2.0, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 11 | 18% | 3.18 | -1.00 | -0.237 | 0.70 | -333.97 | -1.3% | 3.4% | -0.83 | -1.27 | 10.7 |

Skipped by portfolio rules: already in a trade on the symbol: 25

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 1 | 2026-09-16 | 2026-10-08 → 2026-10-30 | 0.5 / 1.5 | grid | +0.337 | 5 | 12 | -0.443 |
| 2 | 2026-09-16 | 2026-10-30 → 2026-11-22 | 0.6 / 1.5 | grid | -0.043 | 7 | 7 | +0.429 |
| 3 | 2026-09-16 | 2026-11-22 → 2026-12-14 | 0.6 / 1.5 | grid | -0.123 | 13 | 0 | n/a |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 19 | 37% | 1.38 | -1.00 | -0.122 | 0.80 | -296.50 | -1.2% | 3.6% | -0.77 | -1.13 | 10.9 |

95% bootstrap interval for OOS expectancy: -0.674R to +0.562R

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.6, R:R ≥ 3.0 → +1.653R over 2 trades.

## Warnings

- **Overfitting risk:** the best thresholds chosen with hindsight earn +1.653R, but out of sample only -0.122R. Expect live results closer to the out-of-sample figure, or worse.
- 20 threshold combinations were tried. The more you try, the more a good-looking result can be luck; trust the out-of-sample numbers, not the best in-sample ones, and do not keep re-tuning to the same data.
- The configured thresholds produced only 11 trades: statistics on so few trades are very noisy.
- No GEX history was available, so the gamma component was missing (its weight was redistributed). Save `gex_snapshot` files going forward to test it.
- No order-book history is available, so iceberg confirmation of absorption is absent in backtests (it is used live).

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D+7D | 9 | 22% | -0.067 | 0.91 |
| 3D | 2 | 0% | -1.000 | 0.00 |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| no_follow_through reclaimed | 8 | 0% | -0.995 | 0.00 |
| follow_through reclaimed | 3 | 67% | +1.784 | 6.35 |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| responsive | 8 | 12% | -0.616 | 0.29 |
| undetermined | 3 | 33% | +0.773 | 2.17 |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| none | 8 | 25% | +0.048 | 1.06 |
| confirmed | 3 | 0% | -0.998 | 0.00 |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| low | 6 | 17% | -0.488 | 0.41 |
| high | 5 | 20% | +0.065 | 1.08 |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| yes | 8 | 25% | +0.048 | 1.06 |
| no | 3 | 0% | -0.998 | 0.00 |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| neutral_center | 4 | 0% | -0.996 | 0.00 |
| neutral_extreme | 3 | 33% | +0.771 | 2.16 |
| non_trend | 2 | 0% | -0.992 | 0.00 |
| double_distribution_trend | 1 | 0% | -1.000 | 0.00 |
| normal_variation | 1 | 100% | +2.047 | n/a |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| balance | 7 | 29% | +0.200 | 1.28 |
| imbalance_up | 3 | 0% | -1.002 | 0.00 |
| imbalance_down | 1 | 0% | -1.000 | 0.00 |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 11 | 18% | -0.237 | 0.71 |

## Method

- Data: Binance USD-M futures `aggTrades` (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 1390, ETHUSDT: 790, SOLUSDT: 1050.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
