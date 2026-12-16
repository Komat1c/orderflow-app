# Backtest: BTCUSDT, ETHUSDT · profile `trend_days`

## In plain words

**Trend days only**: **Too few trades to tell whether it works.** Tested on BTC, ETH, 2024-03-01 to 2024-03-10 (Bybit trades).

- **Trades:** 0, and 0% of them were winners.
- **Result:** +$0 on a $25,000 test account (+0.0%).
- **Worst drop along the way:** 0.0%.
- **What to do:** Test a longer period or more coins before drawing any conclusion.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2024-03-01 → 2024-03-10 (Cairo sessions) · **Generated:** 2026-12-16 07:12 UTC

## Verdict: NOT ENOUGH EVIDENCE

Only 0 out-of-sample trades (need at least 30). Test a longer period or more symbols before drawing any conclusion.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.3, R:R ≥ 1.0, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | 0% | 0.00 | 0.00 | 0.000 | n/a | +0.00 | +0.0% | 0.0% | n/a | n/a | 0.0 |

Skipped by portfolio rules: none

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 0 | 2024-03-01 | 2024-03-01 → 2024-03-03 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 0 | n/a |
| 1 | 2024-03-01 | 2024-03-03 → 2024-03-05 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 0 | n/a |
| 2 | 2024-03-01 | 2024-03-06 → 2024-03-08 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 0 | n/a |
| 3 | 2024-03-01 | 2024-03-08 → 2024-03-10 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 0 | n/a |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | 0% | 0.00 | 0.00 | 0.000 | n/a | +0.00 | +0.0% | 0.0% | n/a | n/a | 0.0 |

95% bootstrap interval for OOS expectancy: n/a (fewer than 2 trades)

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.3, R:R ≥ 1.0 → +0.000R over 0 trades.

## Warnings

- Thresholds were fixed in advance (nothing tuned), so the whole period is out-of-sample. Do not change them after seeing this result.
- No options (GEX) history for this period, so the gamma component was missing (its weight was redistributed). The app records GEX from now on; backtests of recorded days will include it.
- No order-book history for this period, so iceberg confirmation of absorption is absent (it is used live). The app records icebergs from now on.

## Breakdown by setup type (configured thresholds)

## Method

- Data: Bybit USDT perpetual public trades (public.bybit.com, the bot's exchange) (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 0, ETHUSDT: 0.
- Prints replayed (incl. warm-up): BTCUSDT: 20,060,104, ETHUSDT: 13,272,235.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
