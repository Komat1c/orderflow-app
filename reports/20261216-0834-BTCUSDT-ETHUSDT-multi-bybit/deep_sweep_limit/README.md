# Backtest: BTCUSDT, ETHUSDT · profile `deep_sweep_limit`

## In plain words

**Deep sweep, limit entry**: **Lost money.** Tested on BTC, ETH, 2024-01-01 to 2024-12-31 (Bybit trades).

- **Trades:** 76, and 33% of them were winners.
- **Result:** −$2,775 on a $25,000 test account (−11.1%), about −$37 per trade (−0.31R).
- **Worst drop along the way:** 13.1%.
- **Luck?** Not bad luck: even the most hopeful estimate is a loss.
- **What to do:** Don't trade it with real money.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2024-01-01 → 2024-12-31 (Cairo sessions) · **Generated:** 2026-12-16 08:34 UTC

## Verdict: NO EDGE OUT OF SAMPLE

Out-of-sample expectancy -0.306R over 76 trades. Do not trade this live.

![equity curve](equity.svg)

## Results with the configured thresholds

Score ≥ 0.3, R:R ≥ 1.0, 0.5% risk per trade, max 3 open, 6/day, 2.0% daily loss limit, starting equity 25,000.

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 76 | 33% | 1.10 | -0.99 | -0.306 | 0.53 | -2,775.34 | -11.1% | 13.1% | -2.20 | -2.52 | 10.9 |

Skipped by portfolio rules: cooldown after a stop-out: 203, already in a trade on the symbol: 1445, daily loss limit: 16, max trades per day: 4

## Walk-forward (out-of-sample)

4 time-ordered folds, anchored training window. Thresholds chosen on the training data only, then applied unchanged to the next fold.

| Fold | Train from | Test | Chosen score / R:R | How | Train exp. (R) | Train trades | Test trades | Test exp. (R) |
|---|---|---|---|---|---|---|---|---|
| 0 | 2024-01-01 | 2024-01-01 → 2024-04-01 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 14 | -0.861 |
| 1 | 2024-01-01 | 2024-04-01 → 2024-07-02 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 21 | -0.246 |
| 2 | 2024-01-01 | 2024-07-02 → 2024-10-01 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 18 | -0.329 |
| 3 | 2024-01-01 | 2024-10-01 → 2024-12-31 | 0.3 / 1.0 | fixed in advance | n/a | 0 | 23 | -0.007 |

**All test folds together (out-of-sample):**

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 76 | 33% | 1.10 | -0.99 | -0.306 | 0.53 | -2,775.34 | -11.1% | 13.1% | -2.20 | -2.52 | 10.9 |

95% bootstrap interval for OOS expectancy: -0.536R to -0.066R

Best thresholds with hindsight on the whole period (in-sample): score ≥ 0.3, R:R ≥ 1.0 → -0.306R over 76 trades.

## Warnings

- Thresholds were fixed in advance (nothing tuned), so the whole period is out-of-sample. Do not change them after seeing this result.
- No options (GEX) history for this period, so the gamma component was missing (its weight was redistributed). The app records GEX from now on; backtests of recorded days will include it.
- No order-book history for this period, so iceberg confirmation of absorption is absent (it is used live). The app records icebergs from now on.
- Limit entries: 384 of 2128 setups were never filled within 30 s (the price did not trade 1 tick(s) through the bid). Missed setups are not trades and are left out; the ones that did fill include the ones that kept falling.

## Breakdown by setup type (configured thresholds)

**low_type**

| low_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| 3D+7D | 39 | 28% | -0.384 | 0.46 |
| 3D | 37 | 38% | -0.224 | 0.64 |

**sweep**

| sweep | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| follow_through reclaimed | 76 | 33% | -0.306 | 0.54 |

**behavior**

| behavior | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| undetermined | 45 | 36% | -0.299 | 0.53 |
| responsive | 31 | 29% | -0.317 | 0.55 |

**absorption**

| absorption | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| none | 67 | 30% | -0.349 | 0.50 |
| confirmed | 9 | 56% | +0.009 | 1.02 |

**exhaustion**

| exhaustion | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| low | 74 | 32% | -0.339 | 0.50 |
| high | 2 | 50% | +0.883 | 2.78 |

**divergence**

| divergence | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| no | 71 | 31% | -0.347 | 0.49 |
| yes | 5 | 60% | +0.270 | 1.68 |

**day_type**

| day_type | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| neutral_center | 41 | 29% | -0.415 | 0.41 |
| normal_variation | 10 | 20% | -0.693 | 0.13 |
| neutral_extreme | 10 | 40% | +0.102 | 1.17 |
| double_distribution_trend | 7 | 57% | +0.229 | 1.54 |
| non_trend | 5 | 20% | -0.589 | 0.26 |
| normal | 2 | 50% | +0.122 | 1.25 |
| trend | 1 | 100% | +0.745 | n/a |

**state**

| state | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| balance | 50 | 30% | -0.398 | 0.43 |
| imbalance_up | 26 | 38% | -0.130 | 0.79 |

**gex**

| gex | Trades | Win rate | Expectancy (R) | Profit factor |
|---|---|---|---|---|
| unknown | 76 | 33% | -0.306 | 0.54 |

## Method

- Data: Bybit USDT perpetual public trades (public.bybit.com, the bot's exchange) (aggressor side included), prints merged per 1000 ms, price and side (volume at price, delta and highs/lows exact).
- Each 5-minute bar close runs the live code (scanner, auction context, volume nodes, footprint, absorption, exhaustion, scoring). Setups passing the hard vetoes with score ≥ 0.3 and R:R ≥ 1.0 were simulated tick by tick: entry as a resting limit bid 1 tick(s) under the last trade, filled only when traded 1 tick(s) through within 30 s, maker fee 0.020%; stop at the first print at or below it − 5 ticks; targets only when traded 1 tick(s) through, maker fee 0.020%; stop to breakeven after target 1.
- Portfolio rules applied afterwards in signal order (see above).
- Candidates per symbol: BTCUSDT: 936, ETHUSDT: 808.
- Prints replayed (incl. warm-up): BTCUSDT: 234,653,902, ETHUSDT: 168,096,529.
- Files: `trades.csv` (configured), `candidates.csv` (every simulated setup), `summary.json`.
