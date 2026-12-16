# Backtest: BTCUSDT, ETHUSDT · profile `fast_test`

## In plain words

**Fast Test**: **Too few trades to tell whether it works.** Tested on BTC, ETH, 2026-10-17 to 2026-12-15.

- **Trades:** 17, and 41% of them were winners.
- **Result:** +$308 on a $25,000 test account (+1.2%), about +$18 per trade (+0.15R).
- **Worst drop along the way:** 2.2%.
- **What to do:** Test a longer period or more coins before drawing any conclusion.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2026-10-17 → 2026-12-15 (Cairo sessions) · **Generated:** 2026-12-16 08:57 UTC

## Verdict: NOT ENOUGH EVIDENCE

Only 17 out-of-sample trades (need at least 30). Test a longer period or more symbols before drawing any conclusion.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.35, R:R ≥ 1.2, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 17 | 41% | 1.80 | -1.00 | 0.151 | 1.24 | +308.48 | +1.2% | 2.2% | 1.09 | 2.19 | 18.9 |

Skipped by portfolio rules: already in a trade on the symbol: 526, cooldown after a stop-out: 17

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 0 | 2026-10-17 | 2026-10-17 → 2026-10-31 | 0.35 / 1.2 | fixed in advance | n/a | 0 | 3 | -0.359 |
| 1 | 2026-10-17 | 2026-10-31 → 2026-11-15 | 0.35 / 1.2 | fixed in advance | n/a | 0 | 11 | +0.063 |
| 2 | 2026-10-17 | 2026-11-15 → 2026-11-30 | 0.35 / 1.2 | fixed in advance | n/a | 0 | 1 | +3.005 |
| 3 | 2026-10-17 | 2026-11-30 → 2026-12-15 | 0.35 / 1.2 | fixed in advance | n/a | 0 | 2 | -0.027 |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 17 | 41% | 1.80 | -1.00 | 0.151 | 1.24 | +308.48 | +1.2% | 2.2% | 1.09 | 2.19 | 18.9 |

95% bootstrap interval for OOS expectancy: -0.543R to +0.916R

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.35, R:R ≥ 1.2 → +0.151R over 17 trades.

## Warnings

- Thresholds were fixed in advance (nothing tuned), so the whole period is out-of-sample. Do not change them after seeing this result.
- The configured thresholds produced only 17 trades: statistics on so few trades are very noisy.
- No options (GEX) history for this period, so the gamma component was missing (its weight was redistributed). The app records GEX from now on; backtests of recorded days will include it.
- No order-book history for this period, so iceberg confirmation of absorption is absent (it is used live). The app records icebergs from now on.

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D | 11 | 55% | +0.415 | 1.91 |
| 3D+7D | 6 | 17% | -0.332 | 0.60 |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| untested | 9 | 33% | -0.080 | 0.88 |
| follow_through reclaimed | 8 | 50% | +0.411 | 1.82 |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| not_tested | 9 | 33% | -0.080 | 0.88 |
| responsive | 5 | 60% | +0.457 | 2.14 |
| undetermined | 3 | 33% | +0.335 | 1.50 |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| none | 13 | 31% | -0.097 | 0.86 |
| confirmed | 3 | 67% | +0.969 | 3.91 |
| pending | 1 | 100% | +0.924 | n/a |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| low | 16 | 44% | +0.223 | 1.40 |
| high | 1 | 0% | -1.000 | 0.00 |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| no | 11 | 64% | +0.779 | 3.14 |
| yes | 6 | 0% | -1.000 | 0.00 |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| double_distribution_trend | 7 | 14% | -0.725 | 0.15 |
| non_trend | 7 | 57% | +0.464 | 2.08 |
| neutral_center | 2 | 50% | +1.003 | 3.01 |
| normal_variation | 1 | 100% | +2.391 | n/a |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| imbalance_up | 9 | 56% | +0.353 | 1.79 |
| balance | 8 | 25% | -0.075 | 0.90 |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 17 | 41% | +0.151 | 1.26 |

## Method

- Data: Binance USD-M futures `aggTrades` (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 371, ETHUSDT: 323.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
