# Backtest: BTCUSDT, ETHUSDT · profile `seven_day_low`

## In plain words

**7-day lows only**: **Too few trades to tell whether it works.** Tested on BTC, ETH, 2026-10-17 to 2026-12-15.

- **Trades:** 4, and 25% of them were winners.
- **Result:** +$401 on a $25,000 test account (+1.6%), about +$100 per trade (+0.82R).
- **Worst drop along the way:** 1.5%.
- **What to do:** Test a longer period or more coins before drawing any conclusion.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2026-10-17 → 2026-12-15 (Cairo sessions) · **Generated:** 2026-12-16 08:57 UTC

## Verdict: NOT ENOUGH EVIDENCE

Only 4 out-of-sample trades (need at least 30). Test a longer period or more symbols before drawing any conclusion.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.5, R:R ≥ 1.5, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 4 | 25% | 6.28 | -1.00 | 0.821 | 2.07 | +400.74 | +1.6% | 1.5% | 1.24 | 4.64 | 20.1 |

Skipped by portfolio rules: already in a trade on the symbol: 33

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 0 | 2026-10-17 | 2026-10-17 → 2026-10-31 | 0.5 / 1.5 | fixed in advance | n/a | 0 | 1 | -1.000 |
| 1 | 2026-10-17 | 2026-10-31 → 2026-11-15 | 0.5 / 1.5 | fixed in advance | n/a | 0 | 2 | -1.000 |
| 2 | 2026-10-17 | 2026-11-15 → 2026-11-30 | 0.5 / 1.5 | fixed in advance | n/a | 0 | 1 | +6.284 |
| 3 | 2026-10-17 | 2026-11-30 → 2026-12-15 | 0.5 / 1.5 | fixed in advance | n/a | 0 | 0 | n/a |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 4 | 25% | 6.28 | -1.00 | 0.821 | 2.07 | +400.74 | +1.6% | 1.5% | 1.24 | 4.64 | 20.1 |

95% bootstrap interval for OOS expectancy: -1.000R to +4.463R

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.5, R:R ≥ 1.5 → +0.821R over 4 trades.

## Warnings

- Thresholds were fixed in advance (nothing tuned), so the whole period is out-of-sample. Do not change them after seeing this result.
- The configured thresholds produced only 4 trades: statistics on so few trades are very noisy.
- No options (GEX) history for this period, so the gamma component was missing (its weight was redistributed). The app records GEX from now on; backtests of recorded days will include it.
- No order-book history for this period, so iceberg confirmation of absorption is absent (it is used live). The app records icebergs from now on.

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D+7D | 4 | 25% | +0.821 | 2.10 |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| follow_through reclaimed | 4 | 25% | +0.821 | 2.10 |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| undetermined | 2 | 50% | +2.642 | 6.29 |
| responsive | 2 | 0% | -1.000 | 0.00 |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| none | 3 | 33% | +1.428 | 3.14 |
| confirmed | 1 | 0% | -1.000 | 0.00 |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| low | 3 | 33% | +1.428 | 3.14 |
| high | 1 | 0% | -1.000 | 0.00 |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| no | 3 | 0% | -1.000 | 0.00 |
| yes | 1 | 100% | +6.284 | n/a |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| double_distribution_trend | 2 | 0% | -1.000 | 0.00 |
| neutral_center | 2 | 50% | +2.642 | 6.28 |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| balance | 3 | 33% | +1.428 | 3.14 |
| imbalance_up | 1 | 0% | -1.000 | 0.00 |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 4 | 25% | +0.821 | 2.10 |

## Method

- Data: Binance USD-M futures `aggTrades` (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 210, ETHUSDT: 253.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
