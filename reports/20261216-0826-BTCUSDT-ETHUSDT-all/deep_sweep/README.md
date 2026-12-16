# Backtest: BTCUSDT, ETHUSDT · profile `deep_sweep`

## In plain words

**Deep Sweep**: **Too few trades to tell whether it works.** Tested on BTC, ETH, 2026-10-17 to 2026-12-15.

- **Trades:** 10, and 60% of them were winners.
- **Result:** +$562 on a $25,000 test account (+2.2%), about +$56 per trade (+0.45R).
- **Worst drop along the way:** 1.2%.
- **What to do:** Test a longer period or more coins before drawing any conclusion.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2026-10-17 → 2026-12-15 (Cairo sessions) · **Generated:** 2026-12-16 08:57 UTC

## Verdict: NOT ENOUGH EVIDENCE

Only 10 out-of-sample trades (need at least 30). Test a longer period or more symbols before drawing any conclusion.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.3, R:R ≥ 1.0, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 10 | 60% | 1.42 | -1.00 | 0.449 | 2.12 | +562.28 | +2.2% | 1.2% | 2.03 | 5.54 | 28.9 |

Skipped by portfolio rules: already in a trade on the symbol: 637, cooldown after a stop-out: 15

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 0 | 2026-10-17 | 2026-10-17 → 2026-10-31 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 1 | -1.000 |
| 1 | 2026-10-17 | 2026-10-31 → 2026-11-15 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 7 | +0.204 |
| 2 | 2026-10-17 | 2026-11-15 → 2026-11-30 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 1 | +3.005 |
| 3 | 2026-10-17 | 2026-11-30 → 2026-12-15 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 1 | +1.059 |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 10 | 60% | 1.42 | -1.00 | 0.449 | 2.12 | +562.28 | +2.2% | 1.2% | 2.03 | 5.54 | 28.9 |

95% bootstrap interval for OOS expectancy: -0.346R to +1.307R

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.3, R:R ≥ 1.0 → +0.449R over 10 trades.

## Warnings

- Thresholds were fixed in advance (nothing tuned), so the whole period is out-of-sample. Do not change them after seeing this result.
- The configured thresholds produced only 10 trades: statistics on so few trades are very noisy.
- No options (GEX) history for this period, so the gamma component was missing (its weight was redistributed). The app records GEX from now on; backtests of recorded days will include it.
- No order-book history for this period, so iceberg confirmation of absorption is absent (it is used live). The app records icebergs from now on.

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D+7D | 5 | 20% | -0.199 | 0.75 |
| 3D | 5 | 100% | +1.097 | n/a |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| follow_through reclaimed | 10 | 60% | +0.449 | 2.12 |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| responsive | 7 | 71% | +0.498 | 2.74 |
| undetermined | 3 | 33% | +0.335 | 1.50 |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| none | 8 | 62% | +0.625 | 2.67 |
| confirmed | 2 | 50% | -0.253 | 0.49 |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| low | 10 | 60% | +0.449 | 2.12 |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| no | 10 | 60% | +0.449 | 2.12 |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| non_trend | 4 | 75% | +0.487 | 2.95 |
| double_distribution_trend | 3 | 33% | -0.288 | 0.57 |
| neutral_center | 2 | 50% | +1.003 | 3.01 |
| neutral_extreme | 1 | 100% | +1.401 | n/a |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| balance | 6 | 50% | +0.424 | 1.85 |
| imbalance_up | 4 | 75% | +0.487 | 2.95 |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 10 | 60% | +0.449 | 2.12 |

## Method

- Data: Binance USD-M futures `aggTrades` (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 350, ETHUSDT: 312.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
