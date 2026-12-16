# Backtest: BTCUSDT, ETHUSDT · profile `confirmed_turn`

## In plain words

**Wait for the turn**: **Too few trades to tell whether it works.** Tested on BTC, ETH, 2024-03-01 to 2024-03-10 (Bybit trades).

- **Trades:** 2, and 0% of them were winners.
- **Result:** −$253 on a $25,000 test account (−1.0%), about −$126 per trade (−1.01R).
- **Worst drop along the way:** 1.0%.
- **What to do:** Test a longer period or more coins before drawing any conclusion.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2024-03-01 → 2024-03-10 (Cairo sessions) · **Generated:** 2026-12-16 07:12 UTC

## Verdict: NOT ENOUGH EVIDENCE

Only 2 out-of-sample trades (need at least 30). Test a longer period or more symbols before drawing any conclusion.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.3, R:R ≥ 1.0, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 2 | 0% | 0.00 | -1.01 | -1.014 | 0.00 | -252.81 | -1.0% | 1.0% | -9.06 | -8.10 | 0.3 |

Skipped by portfolio rules: cooldown after a stop-out: 9, already in a trade on the symbol: 1

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 0 | 2024-03-01 | 2024-03-01 → 2024-03-03 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 0 | n/a |
| 1 | 2024-03-01 | 2024-03-03 → 2024-03-05 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 2 | -1.014 |
| 2 | 2024-03-01 | 2024-03-06 → 2024-03-08 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 0 | n/a |
| 3 | 2024-03-01 | 2024-03-08 → 2024-03-10 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 0 | n/a |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 2 | 0% | 0.00 | -1.01 | -1.014 | 0.00 | -252.81 | -1.0% | 1.0% | -9.06 | -8.10 | 0.3 |

95% bootstrap interval for OOS expectancy: -1.027R to -1.000R

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.3, R:R ≥ 1.0 → -1.014R over 2 trades.

## Warnings

- Thresholds were fixed in advance (nothing tuned), so the whole period is out-of-sample. Do not change them after seeing this result.
- The configured thresholds produced only 2 trades: statistics on so few trades are very noisy.
- No options (GEX) history for this period, so the gamma component was missing (its weight was redistributed). The app records GEX from now on; backtests of recorded days will include it.
- No order-book history for this period, so iceberg confirmation of absorption is absent (it is used live). The app records icebergs from now on.

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D | 2 | 0% | -1.014 | 0.00 |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| follow_through reclaimed | 2 | 0% | -1.014 | 0.00 |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| responsive | 2 | 0% | -1.014 | 0.00 |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| none | 2 | 0% | -1.014 | 0.00 |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| low | 2 | 0% | -1.014 | 0.00 |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| no | 2 | 0% | -1.014 | 0.00 |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| neutral_center | 2 | 0% | -1.014 | 0.00 |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| imbalance_up | 2 | 0% | -1.014 | 0.00 |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 2 | 0% | -1.014 | 0.00 |

## Method

- Data: Bybit USDT perpetual public trades (public.bybit.com, the bot's exchange) (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 10, ETHUSDT: 2.
- Prints replayed (incl. warm-up): BTCUSDT: 20,060,104, ETHUSDT: 13,272,235.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
