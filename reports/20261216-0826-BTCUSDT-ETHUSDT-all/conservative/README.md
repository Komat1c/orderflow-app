# Backtest: BTCUSDT, ETHUSDT · profile `conservative`

## In plain words

**Conservative**: **Too few trades to tell whether it works.** Tested on BTC, ETH, 2026-10-17 to 2026-12-15.

- **Trades:** 1, and 100% of them were winners.
- **Result:** +$538 on a $25,000 test account (+2.2%), about +$538 per trade (+4.31R).
- **Worst drop along the way:** 0.0%.
- **What to do:** Test a longer period or more coins before drawing any conclusion.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2026-10-17 → 2026-12-15 (Cairo sessions) · **Generated:** 2026-12-16 08:57 UTC

## Verdict: NOT ENOUGH EVIDENCE

Only 1 out-of-sample trades (need at least 30). Test a longer period or more symbols before drawing any conclusion.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.68, R:R ≥ 2.5, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 100% | 4.31 | 0.00 | 4.306 | n/a | +538.25 | +2.2% | 0.0% | 2.47 | n/a | 53.1 |

Skipped by portfolio rules: already in a trade on the symbol: 4

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 0 | 2026-10-17 | 2026-10-17 → 2026-10-31 | 0.68 / 2.5 | fixed in advance | n/a | 0 | 0 | n/a |
| 1 | 2026-10-17 | 2026-10-31 → 2026-11-15 | 0.68 / 2.5 | fixed in advance | n/a | 0 | 0 | n/a |
| 2 | 2026-10-17 | 2026-11-15 → 2026-11-30 | 0.68 / 2.5 | fixed in advance | n/a | 0 | 1 | +4.306 |
| 3 | 2026-10-17 | 2026-11-30 → 2026-12-15 | 0.68 / 2.5 | fixed in advance | n/a | 0 | 0 | n/a |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 100% | 4.31 | 0.00 | 4.306 | n/a | +538.25 | +2.2% | 0.0% | 2.47 | n/a | 53.1 |

95% bootstrap interval for OOS expectancy: n/a (fewer than 2 trades)

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.68, R:R ≥ 2.5 → +4.306R over 1 trades.

## Warnings

- Thresholds were fixed in advance (nothing tuned), so the whole period is out-of-sample. Do not change them after seeing this result.
- The configured thresholds produced only 1 trades: statistics on so few trades are very noisy.
- No options (GEX) history for this period, so the gamma component was missing (its weight was redistributed). The app records GEX from now on; backtests of recorded days will include it.
- No order-book history for this period, so iceberg confirmation of absorption is absent (it is used live). The app records icebergs from now on.

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D+7D | 1 | 100% | +4.306 | n/a |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| follow_through reclaimed | 1 | 100% | +4.306 | n/a |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| undetermined | 1 | 100% | +4.306 | n/a |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| none | 1 | 100% | +4.306 | n/a |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| high | 1 | 100% | +4.306 | n/a |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| yes | 1 | 100% | +4.306 | n/a |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| neutral_extreme | 1 | 100% | +4.306 | n/a |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| balance | 1 | 100% | +4.306 | n/a |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 1 | 100% | +4.306 | n/a |

## Method

- Data: Binance USD-M futures `aggTrades` (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 371, ETHUSDT: 323.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
