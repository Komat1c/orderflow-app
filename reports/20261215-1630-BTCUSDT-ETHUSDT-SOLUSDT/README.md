# Backtest: BTCUSDT, ETHUSDT, SOLUSDT

## In plain words

**Lost money.** Tested on BTC, ETH, SOL, 2026-03-01 to 2026-09-15.

- **Trades:** 33, and 21% of them were winners.
- **Result:** −$1,053 on a $25,000 test account (−4.2%), about −$32 per trade (−0.25R).
- **Worst drop along the way:** 6.0%.
- **Luck?** Somewhere between −0.75R and +0.33R per trade, so it could be break-even.
- **What to do:** Don't trade it with real money.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2026-03-01 → 2026-09-15 (Cairo sessions) · **Generated:** 2026-12-15 18:00 UTC

## Verdict: NO EDGE OUT OF SAMPLE

Out-of-sample expectancy -0.249R over 33 trades. Do not trade this live.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.6, R:R ≥ 2.0, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 4 | 0% | 0.00 | -1.00 | -0.997 | 0.00 | -495.03 | -2.0% | 2.0% | -2.73 | -2.70 | 6.5 |

Skipped by portfolio rules: already in a trade on the symbol: 12

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 1 | 2026-03-01 | 2026-04-19 → 2026-06-08 | 0.4 / 1.5 | grid | -0.998 | 5 | 17 | +0.005 |
| 2 | 2026-03-01 | 2026-06-08 → 2026-07-28 | 0.4 / 3.0 | grid | +0.817 | 6 | 8 | -0.434 |
| 3 | 2026-03-01 | 2026-07-28 → 2026-09-15 | 0.4 / 2.5 | grid | +0.123 | 18 | 8 | -0.604 |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 33 | 21% | 2.54 | -1.00 | -0.249 | 0.67 | -1,052.57 | -4.2% | 6.0% | -1.29 | -2.08 | 5.6 |

95% bootstrap interval for OOS expectancy: -0.751R to +0.328R

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.4, R:R ≥ 3.0 → -0.070R over 20 trades.

## Warnings

- 20 threshold combinations were tried. The more you try, the more a good-looking result can be luck; trust the out-of-sample numbers, not the best in-sample ones, and do not keep re-tuning to the same data.
- The configured thresholds produced only 4 trades: statistics on so few trades are very noisy.
- No GEX history was available, so the gamma component was missing (its weight was redistributed). Save `gex_snapshot` files going forward to test it.
- No order-book history is available, so iceberg confirmation of absorption is absent in backtests (it is used live).

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D+7D | 3 | 0% | -0.996 | 0.00 |
| 3D | 1 | 0% | -1.001 | 0.00 |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| follow_through reclaimed | 3 | 0% | -0.996 | 0.00 |
| untested | 1 | 0% | -1.001 | 0.00 |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| responsive | 3 | 0% | -0.996 | 0.00 |
| not_tested | 1 | 0% | -1.001 | 0.00 |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| none | 2 | 0% | -0.995 | 0.00 |
| confirmed | 2 | 0% | -1.000 | 0.00 |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| high | 2 | 0% | -0.995 | 0.00 |
| low | 2 | 0% | -1.000 | 0.00 |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| yes | 2 | 0% | -0.995 | 0.00 |
| no | 2 | 0% | -1.000 | 0.00 |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| non_trend | 3 | 0% | -0.997 | 0.00 |
| double_distribution_trend | 1 | 0% | -0.999 | 0.00 |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| balance | 4 | 0% | -0.997 | 0.00 |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 4 | 0% | -0.997 | 0.00 |

## Method

- Data: Binance USD-M futures `aggTrades` (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 546, ETHUSDT: 404, SOLUSDT: 487.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
