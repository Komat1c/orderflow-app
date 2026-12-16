# Backtest: BTCUSDT, ETHUSDT · profile `delta_divergence`

## In plain words

**Delta Divergence**: **Too few trades to tell whether it works.** Tested on BTC, ETH, 2026-10-17 to 2026-12-15.

- **Trades:** 13, and 31% of them were winners.
- **Result:** −$168 on a $25,000 test account (−0.7%), about −$13 per trade (−0.10R).
- **Worst drop along the way:** 3.2%.
- **What to do:** Test a longer period or more coins before drawing any conclusion.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2026-10-17 → 2026-12-15 (Cairo sessions) · **Generated:** 2026-12-16 08:57 UTC

## Verdict: NOT ENOUGH EVIDENCE

Only 13 out-of-sample trades (need at least 30). Test a longer period or more symbols before drawing any conclusion.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.3, R:R ≥ 1.5, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 13 | 31% | 1.94 | -1.00 | -0.095 | 0.85 | -168.11 | -0.7% | 3.2% | -0.44 | -1.16 | 14.6 |

Skipped by portfolio rules: already in a trade on the symbol: 39, cooldown after a stop-out: 2

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 0 | 2026-10-17 | 2026-10-17 → 2026-10-31 | 0.3 / 1.5 | fixed in advance | n/a | 0 | 2 | -1.000 |
| 1 | 2026-10-17 | 2026-10-31 → 2026-11-15 | 0.3 / 1.5 | fixed in advance | n/a | 0 | 9 | -0.502 |
| 2 | 2026-10-17 | 2026-11-15 → 2026-11-30 | 0.3 / 1.5 | fixed in advance | n/a | 0 | 1 | +6.284 |
| 3 | 2026-10-17 | 2026-11-30 → 2026-12-15 | 0.3 / 1.5 | fixed in advance | n/a | 0 | 1 | -1.000 |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 13 | 31% | 1.94 | -1.00 | -0.095 | 0.85 | -168.11 | -0.7% | 3.2% | -0.44 | -1.16 | 14.6 |

95% bootstrap interval for OOS expectancy: -0.887R to +1.146R

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.3, R:R ≥ 1.5 → -0.095R over 13 trades.

## Warnings

- Thresholds were fixed in advance (nothing tuned), so the whole period is out-of-sample. Do not change them after seeing this result.
- The configured thresholds produced only 13 trades: statistics on so few trades are very noisy.
- No options (GEX) history for this period, so the gamma component was missing (its weight was redistributed). The app records GEX from now on; backtests of recorded days will include it.
- No order-book history for this period, so iceberg confirmation of absorption is absent (it is used live). The app records icebergs from now on.

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D | 8 | 38% | -0.440 | 0.30 |
| 3D+7D | 5 | 20% | +0.457 | 1.57 |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| follow_through reclaimed | 7 | 57% | +0.681 | 2.59 |
| untested | 6 | 0% | -1.000 | 0.00 |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| not_tested | 6 | 0% | -1.000 | 0.00 |
| undetermined | 5 | 60% | +1.030 | 3.58 |
| responsive | 2 | 50% | -0.191 | 0.62 |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| none | 12 | 25% | -0.154 | 0.79 |
| pending | 1 | 100% | +0.617 | n/a |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| low | 12 | 33% | -0.019 | 0.97 |
| high | 1 | 0% | -1.000 | 0.00 |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| yes | 13 | 31% | -0.095 | 0.86 |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| double_distribution_trend | 6 | 0% | -1.000 | 0.00 |
| non_trend | 4 | 50% | -0.230 | 0.54 |
| neutral_center | 3 | 67% | +1.896 | 6.69 |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| imbalance_up | 7 | 43% | -0.360 | 0.37 |
| balance | 6 | 17% | +0.214 | 1.26 |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 13 | 31% | -0.095 | 0.86 |

## Method

- Data: Binance USD-M futures `aggTrades` (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 32, ETHUSDT: 34.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
