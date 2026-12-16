# Backtest: BTCUSDT, ETHUSDT · profile `deep_sweep`

## In plain words

**Deep Sweep**: **Lost money.** Tested on BTC, ETH, 2025-01-01 to 2025-12-31.

- **Trades:** 78, and 32% of them were winners.
- **Result:** −$2,481 on a $25,000 test account (−9.9%), about −$32 per trade (−0.26R).
- **Worst drop along the way:** 10.6%.
- **Luck?** Somewhere between −0.51R and +0.00R per trade, so it could be break-even.
- **What to do:** Don't trade it with real money.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2025-01-01 → 2025-12-31 (Cairo sessions) · **Generated:** 2026-12-16 02:25 UTC

## Verdict: NO EDGE OUT OF SAMPLE

Out-of-sample expectancy -0.264R over 78 trades. Do not trade this live.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.3, R:R ≥ 1.0, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 78 | 32% | 1.30 | -1.00 | -0.264 | 0.61 | -2,481.33 | -9.9% | 10.6% | -1.76 | -2.26 | 14.0 |

Skipped by portfolio rules: already in a trade on the symbol: 1907, cooldown after a stop-out: 154, max trades per day: 7

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 0 | 2025-01-01 | 2025-01-01 → 2025-04-02 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 23 | -0.018 |
| 1 | 2025-01-01 | 2025-04-02 → 2025-07-02 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 7 | -0.343 |
| 2 | 2025-01-01 | 2025-07-02 → 2025-10-01 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 21 | -0.649 |
| 3 | 2025-01-01 | 2025-10-01 → 2025-12-31 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 27 | -0.152 |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 78 | 32% | 1.30 | -1.00 | -0.264 | 0.61 | -2,481.33 | -9.9% | 10.6% | -1.76 | -2.26 | 14.0 |

95% bootstrap interval for OOS expectancy: -0.514R to +0.003R

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.3, R:R ≥ 1.0 → -0.264R over 78 trades.

## Warnings

- 1 threshold combinations were tried. The more you try, the more a good-looking result can be luck; trust the out-of-sample numbers, not the best in-sample ones, and do not keep re-tuning to the same data.
- 4 fold(s) had too few training trades and fell back to the configured thresholds.
- No GEX history was available, so the gamma component was missing (its weight was redistributed). Save `gex_snapshot` files going forward to test it.
- No order-book history is available, so iceberg confirmation of absorption is absent in backtests (it is used live).

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D+7D | 40 | 28% | -0.287 | 0.60 |
| 3D | 38 | 37% | -0.239 | 0.62 |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| follow_through reclaimed | 78 | 32% | -0.264 | 0.61 |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| undetermined | 48 | 40% | -0.103 | 0.83 |
| responsive | 30 | 20% | -0.520 | 0.35 |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| none | 66 | 35% | -0.222 | 0.66 |
| confirmed | 9 | 11% | -0.761 | 0.14 |
| pending | 3 | 33% | +0.319 | 1.48 |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| low | 72 | 35% | -0.202 | 0.69 |
| high | 6 | 0% | -0.999 | 0.00 |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| no | 67 | 34% | -0.197 | 0.70 |
| yes | 11 | 18% | -0.670 | 0.18 |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| neutral_center | 26 | 23% | -0.430 | 0.44 |
| neutral_extreme | 16 | 12% | -0.690 | 0.21 |
| double_distribution_trend | 13 | 62% | +0.427 | 2.11 |
| normal_variation | 13 | 31% | -0.461 | 0.33 |
| non_trend | 7 | 43% | -0.248 | 0.57 |
| trend | 3 | 67% | +1.280 | 4.84 |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| balance | 50 | 32% | -0.267 | 0.61 |
| imbalance_up | 28 | 32% | -0.258 | 0.62 |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 78 | 32% | -0.264 | 0.61 |

## Method

- Data: Binance USD-M futures `aggTrades` (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 1011, ETHUSDT: 1135.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
