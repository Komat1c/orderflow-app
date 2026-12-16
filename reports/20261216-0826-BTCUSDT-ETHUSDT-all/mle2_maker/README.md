# Backtest: BTCUSDT, ETHUSDT · profile `mle2_maker`

## In plain words

**MLE 2.0 Maker**: **Too few trades to tell whether it works.** Tested on BTC, ETH, 2026-10-17 to 2026-12-15.

- **Trades:** 5, and 80% of them were winners.
- **Result:** +$739 on a $25,000 test account (+3.0%), about +$148 per trade (+1.18R).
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

Score ≥ 0.55, R:R ≥ 1.5, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 5 | 80% | 1.73 | -1.05 | 1.176 | 6.62 | +738.87 | +3.0% | 0.5% | 2.95 | 13.68 | 26.4 |

Skipped by portfolio rules: already in a trade on the symbol: 19

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 0 | 2026-10-17 | 2026-10-17 → 2026-10-31 | 0.55 / 1.5 | fixed in advance | n/a | 0 | 1 | -1.052 |
| 1 | 2026-10-17 | 2026-10-31 → 2026-11-15 | 0.55 / 1.5 | fixed in advance | n/a | 0 | 3 | +0.854 |
| 2 | 2026-10-17 | 2026-11-15 → 2026-11-30 | 0.55 / 1.5 | fixed in advance | n/a | 0 | 1 | +4.372 |
| 3 | 2026-10-17 | 2026-11-30 → 2026-12-15 | 0.55 / 1.5 | fixed in advance | n/a | 0 | 0 | n/a |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 5 | 80% | 1.73 | -1.05 | 1.176 | 6.62 | +738.87 | +3.0% | 0.5% | 2.95 | 13.68 | 26.4 |

95% bootstrap interval for OOS expectancy: -0.242R to +3.012R

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.55, R:R ≥ 1.5 → +1.176R over 5 trades.

## Warnings

- Thresholds were fixed in advance (nothing tuned), so the whole period is out-of-sample. Do not change them after seeing this result.
- The configured thresholds produced only 5 trades: statistics on so few trades are very noisy.
- No options (GEX) history for this period, so the gamma component was missing (its weight was redistributed). The app records GEX from now on; backtests of recorded days will include it.
- No order-book history for this period, so iceberg confirmation of absorption is absent (it is used live). The app records icebergs from now on.

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D | 3 | 100% | +0.854 | n/a |
| 3D+7D | 2 | 50% | +1.660 | 4.16 |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| follow_through reclaimed | 5 | 80% | +1.176 | 6.59 |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| undetermined | 3 | 67% | +1.246 | 4.55 |
| responsive | 2 | 100% | +1.073 | n/a |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| none | 3 | 100% | +2.106 | n/a |
| confirmed | 2 | 50% | -0.218 | 0.59 |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| low | 4 | 75% | +0.377 | 2.44 |
| high | 1 | 100% | +4.372 | n/a |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| no | 3 | 67% | +0.364 | 2.04 |
| yes | 2 | 100% | +2.395 | n/a |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| double_distribution_trend | 1 | 0% | -1.052 | 0.00 |
| neutral_center | 1 | 100% | +0.417 | n/a |
| normal_variation | 1 | 100% | +1.528 | n/a |
| non_trend | 1 | 100% | +0.617 | n/a |
| neutral_extreme | 1 | 100% | +4.372 | n/a |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| imbalance_up | 3 | 67% | -0.006 | 0.98 |
| balance | 2 | 100% | +2.950 | n/a |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 5 | 80% | +1.176 | 6.59 |

## Method

- Data: Binance USD-M futures `aggTrades` (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 390, ETHUSDT: 334.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
