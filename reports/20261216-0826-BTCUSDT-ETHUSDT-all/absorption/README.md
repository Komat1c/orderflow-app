# Backtest: BTCUSDT, ETHUSDT · profile `absorption`

## In plain words

**Absorption**: **Too few trades to tell whether it works.** Tested on BTC, ETH, 2026-10-17 to 2026-12-15.

- **Trades:** 5, and 60% of them were winners.
- **Result:** +$436 on a $25,000 test account (+1.7%), about +$87 per trade (+0.70R).
- **Worst drop along the way:** 0.5%.
- **What to do:** Test a longer period or more coins before drawing any conclusion.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2026-10-17 → 2026-12-15 (Cairo sessions) · **Generated:** 2026-12-16 08:57 UTC

## Verdict: NOT ENOUGH EVIDENCE

Only 5 out-of-sample trades (need at least 30). Test a longer period or more symbols before drawing any conclusion.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.3, R:R ≥ 1.5, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 5 | 60% | 1.83 | -1.00 | 0.700 | 2.72 | +436.29 | +1.7% | 0.5% | 2.37 | 8.54 | 20.7 |

Skipped by portfolio rules: already in a trade on the symbol: 14

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 0 | 2026-10-17 | 2026-10-17 → 2026-10-31 | 0.3 / 1.5 | fixed in advance | n/a | 0 | 2 | +0.226 |
| 1 | 2026-10-17 | 2026-10-31 → 2026-11-15 | 0.3 / 1.5 | fixed in advance | n/a | 0 | 3 | +1.016 |
| 2 | 2026-10-17 | 2026-11-15 → 2026-11-30 | 0.3 / 1.5 | fixed in advance | n/a | 0 | 0 | n/a |
| 3 | 2026-10-17 | 2026-11-30 → 2026-12-15 | 0.3 / 1.5 | fixed in advance | n/a | 0 | 0 | n/a |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 5 | 60% | 1.83 | -1.00 | 0.700 | 2.72 | +436.29 | +1.7% | 0.5% | 2.37 | 8.54 | 20.7 |

95% bootstrap interval for OOS expectancy: -0.673R to +2.138R

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.3, R:R ≥ 1.5 → +0.700R over 5 trades.

## Warnings

- Thresholds were fixed in advance (nothing tuned), so the whole period is out-of-sample. Do not change them after seeing this result.
- The configured thresholds produced only 5 trades: statistics on so few trades are very noisy.
- No options (GEX) history for this period, so the gamma component was missing (its weight was redistributed). The app records GEX from now on; backtests of recorded days will include it.
- No order-book history for this period, so iceberg confirmation of absorption is absent (it is used live). The app records icebergs from now on.

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D | 3 | 100% | +1.833 | n/a |
| 3D+7D | 2 | 0% | -1.000 | 0.00 |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| untested | 3 | 67% | +1.288 | 4.86 |
| follow_through reclaimed | 2 | 50% | -0.182 | 0.64 |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| not_tested | 3 | 67% | +1.288 | 4.86 |
| undetermined | 1 | 0% | -1.000 | 0.00 |
| responsive | 1 | 100% | +0.637 | n/a |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| confirmed | 3 | 67% | +1.288 | 4.86 |
| pending | 2 | 50% | -0.182 | 0.64 |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| low | 5 | 60% | +0.700 | 2.75 |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| no | 5 | 60% | +0.700 | 2.75 |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| double_distribution_trend | 3 | 33% | -0.183 | 0.73 |
| non_trend | 2 | 100% | +2.025 | n/a |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| imbalance_up | 4 | 75% | +1.125 | 5.50 |
| balance | 1 | 0% | -1.000 | 0.00 |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 5 | 60% | +0.700 | 2.75 |

## Method

- Data: Binance USD-M futures `aggTrades` (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 16, ETHUSDT: 25.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
