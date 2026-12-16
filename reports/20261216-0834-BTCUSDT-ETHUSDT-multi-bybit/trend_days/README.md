# Backtest: BTCUSDT, ETHUSDT · profile `trend_days`

## In plain words

**Trend days only**: **Too few trades to tell whether it works.** Tested on BTC, ETH, 2024-01-01 to 2024-12-31 (Bybit trades).

- **Trades:** 9, and 56% of them were winners.
- **Result:** +$135 on a $25,000 test account (+0.5%), about +$15 per trade (+0.12R).
- **Worst drop along the way:** 1.0%.
- **What to do:** Test a longer period or more coins before drawing any conclusion.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2024-01-01 → 2024-12-31 (Cairo sessions) · **Generated:** 2026-12-16 08:34 UTC

## Verdict: NOT ENOUGH EVIDENCE

Only 9 out-of-sample trades (need at least 30). Test a longer period or more symbols before drawing any conclusion.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.3, R:R ≥ 1.0, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 9 | 56% | 1.02 | -1.00 | 0.123 | 1.27 | +135.00 | +0.5% | 1.0% | 0.31 | 0.55 | 20.2 |

Skipped by portfolio rules: already in a trade on the symbol: 410

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 0 | 2024-01-01 | 2024-01-01 → 2024-04-01 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 0 | n/a |
| 1 | 2024-01-01 | 2024-04-01 → 2024-07-02 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 3 | +0.027 |
| 2 | 2024-01-01 | 2024-07-02 → 2024-10-01 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 5 | +0.406 |
| 3 | 2024-01-01 | 2024-10-01 → 2024-12-31 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 1 | -1.000 |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 9 | 56% | 1.02 | -1.00 | 0.123 | 1.27 | +135.00 | +0.5% | 1.0% | 0.31 | 0.55 | 20.2 |

95% bootstrap interval for OOS expectancy: -0.619R to +0.943R

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.3, R:R ≥ 1.0 → +0.123R over 9 trades.

## Warnings

- Thresholds were fixed in advance (nothing tuned), so the whole period is out-of-sample. Do not change them after seeing this result.
- The configured thresholds produced only 9 trades: statistics on so few trades are very noisy.
- No options (GEX) history for this period, so the gamma component was missing (its weight was redistributed). The app records GEX from now on; backtests of recorded days will include it.
- No order-book history for this period, so iceberg confirmation of absorption is absent (it is used live). The app records icebergs from now on.

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D+7D | 6 | 50% | +0.183 | 1.37 |
| 3D | 3 | 67% | +0.003 | 1.01 |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| follow_through reclaimed | 9 | 56% | +0.123 | 1.28 |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| undetermined | 6 | 50% | -0.205 | 0.59 |
| responsive | 3 | 67% | +0.780 | 3.34 |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| none | 8 | 50% | +0.044 | 1.09 |
| confirmed | 1 | 100% | +0.759 | n/a |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| low | 8 | 50% | -0.196 | 0.61 |
| high | 1 | 100% | +2.676 | n/a |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| no | 8 | 50% | +0.044 | 1.09 |
| yes | 1 | 100% | +0.759 | n/a |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| double_distribution_trend | 8 | 50% | +0.053 | 1.11 |
| trend | 1 | 100% | +0.688 | n/a |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| balance | 5 | 40% | -0.398 | 0.34 |
| imbalance_up | 4 | 75% | +0.775 | 4.10 |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 9 | 56% | +0.123 | 1.28 |

## Method

- Data: Bybit USDT perpetual public trades (public.bybit.com, the bot's exchange) (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry at the next print + 5 ticks, taker fee 0.050%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 364, ETHUSDT: 55.
- Prints replayed (incl. warm-up): BTCUSDT: 234,653,902, ETHUSDT: 168,096,529.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
