# Backtest: BTCUSDT, ETHUSDT · profile `standard`

## In plain words

**Standard**: **Too few trades to tell whether it works.** Tested on BTC, ETH, 2026-10-17 to 2026-12-15.

- **Trades:** 2, and 100% of them were winners.
- **Result:** +$454 on a $25,000 test account (+1.8%), about +$227 per trade (+1.81R).
- **Worst drop along the way:** 0.0%.
- **What to do:** Test a longer period or more coins before drawing any conclusion.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2026-10-17 → 2026-12-15 (Cairo sessions) · **Generated:** 2026-12-16 08:57 UTC

## Verdict: NOT ENOUGH EVIDENCE

Only 2 out-of-sample trades (need at least 30). Test a longer period or more symbols before drawing any conclusion.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.6, R:R ≥ 2.0, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 2 | 100% | 2.46 | 0.00 | 2.463 | n/a | +617.50 | +2.5% | 0.0% | 2.80 | n/a | 31.0 |

Skipped by portfolio rules: already in a trade on the symbol: 6

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 1 | 2026-10-17 | 2026-10-31 → 2026-11-15 | 0.6 / 2.0 | default (too few training trades) | n/a | 0 | 1 | +0.621 |
| 2 | 2026-10-17 | 2026-11-15 → 2026-11-30 | 0.4 / 2.0 | grid | +0.180 | 8 | 1 | +3.005 |
| 3 | 2026-10-17 | 2026-11-30 → 2026-12-15 | 0.5 / 2.0 | grid | +0.994 | 7 | 0 | n/a |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 2 | 100% | 1.81 | 0.00 | 1.813 | n/a | +454.37 | +1.8% | 0.0% | 3.34 | n/a | 32.1 |

95% bootstrap interval for OOS expectancy: +0.621R to +3.005R

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.6, R:R ≥ 2.5 → +4.306R over 1 trades.

## Warnings

- **Overfitting risk:** the best thresholds chosen with hindsight earn +4.306R, but out of sample only +1.813R. Expect live results closer to the out-of-sample figure, or worse.
- 20 threshold combinations were tried. The more you try, the more a good-looking result can be luck; trust the out-of-sample numbers, not the best in-sample ones, and do not keep re-tuning to the same data.
- 1 fold(s) had too few training trades and fell back to the configured thresholds.
- The configured thresholds produced only 2 trades: statistics on so few trades are very noisy.
- No options (GEX) history for this period, so the gamma component was missing (its weight was redistributed). The app records GEX from now on; backtests of recorded days will include it.
- No order-book history for this period, so iceberg confirmation of absorption is absent (it is used live). The app records icebergs from now on.

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D | 1 | 100% | +0.621 | n/a |
| 3D+7D | 1 | 100% | +4.306 | n/a |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| follow_through reclaimed | 2 | 100% | +2.463 | n/a |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| undetermined | 2 | 100% | +2.463 | n/a |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| none | 2 | 100% | +2.463 | n/a |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| low | 1 | 100% | +0.621 | n/a |
| high | 1 | 100% | +4.306 | n/a |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| yes | 2 | 100% | +2.463 | n/a |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| neutral_center | 1 | 100% | +0.621 | n/a |
| neutral_extreme | 1 | 100% | +4.306 | n/a |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| imbalance_up | 1 | 100% | +0.621 | n/a |
| balance | 1 | 100% | +4.306 | n/a |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 2 | 100% | +2.463 | n/a |

## Method

- Data: Binance USD-M futures `aggTrades` (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 371, ETHUSDT: 323.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
