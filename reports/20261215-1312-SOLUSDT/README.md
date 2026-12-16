# Backtest: SOLUSDT

## In plain words

**Too few trades to tell whether it works.** Tested on SOL, 2026-12-12 to 2026-12-14.

- **Trades:** 0, and 0% of them were winners.
- **Result:** +$0 on a $25,000 test account (+0.0%).
- **Worst drop along the way:** 0.0%.
- **What to do:** Test a longer period or more coins before drawing any conclusion.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2026-12-12 → 2026-12-14 (Cairo sessions) · **Generated:** 2026-12-15 13:14 UTC

## Verdict: NOT ENOUGH EVIDENCE

Only 0 out-of-sample trades (need at least 30). Test a longer period or more symbols before drawing any conclusion.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.6, R:R ≥ 2.0, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | 0% | 0.00 | 0.00 | 0.000 | n/a | +0.00 | +0.0% | 0.0% | n/a | n/a | 0.0 |

Skipped by portfolio rules: none

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 1 | 2026-12-11 | 2026-12-12 → 2026-12-13 | 0.6 / 2.0 | default (too few training trades) | n/a | 0 | 0 | n/a |
| 2 | 2026-12-11 | 2026-12-13 → 2026-12-14 | 0.6 / 2.0 | default (too few training trades) | n/a | 0 | 0 | n/a |
| 3 | 2026-12-11 | 2026-12-14 → 2026-12-14 | 0.6 / 2.0 | default (too few training trades) | n/a | 0 | 0 | n/a |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | 0% | 0.00 | 0.00 | 0.000 | n/a | +0.00 | +0.0% | 0.0% | n/a | n/a | 0.0 |

95% bootstrap interval for OOS expectancy: n/a (fewer than 2 trades)

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.4, R:R ≥ 1.5 → -1.000R over 1 trades.

## Warnings

- 20 threshold combinations were tried. The more you try, the more a good-looking result can be luck; trust the out-of-sample numbers, not the best in-sample ones, and do not keep re-tuning to the same data.
- 3 fold(s) had too few training trades and fell back to the configured thresholds.
- No GEX history was available, so the gamma component was missing (its weight was redistributed). Save `gex_snapshot` files going forward to test it.
- No order-book history is available, so iceberg confirmation of absorption is absent in backtests (it is used live).

## Breakdown by setup type (configured thresholds)

## Method

- Data: Binance USD-M futures `aggTrades` (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: SOLUSDT: 11.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
