# Backtest: all strategies · BTCUSDT, ETHUSDT

## In plain words

**None of the 4 strategies made money reliably.** Tested on BTC, ETH, 2024-01-01 to 2024-12-31 (Bybit trades).

| Strategy | Trades | Per trade | Verdict |
|---|---|---|---|
| Wait for the turn | 72 | −0.24R | Loses |
| Deep Sweep | 73 | −0.30R | Loses |
| Deep sweep, limit entry | 76 | −0.31R | Loses |
| Trend days only | 9 | +0.12R | Too few trades |

**All of them together, as the bot would trade:** −$3,399 on $25,000 (−13.6%), 90 trades, worst drop 15.0%.

**What to do:** Don't trade any of them with real money.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2024-01-01 → 2024-12-31 (Cairo sessions) · **Generated:** 2026-12-16 08:34 UTC

4 strategies scored on **the same replay** of every real trade (each also has its own full report: tap its name).

## Result: None of the 4 strategies shows an edge after correcting for 4 tests.

| # | Strategy | OOS trades | Win rate | Expectancy (R) | 95% range | Range corrected for 4 tests | Edge after correction | Verdict |
|---|---|---|---|---|---|---|---|---|
| 1 | [confirmed_turn](confirmed_turn/README.md) | 72 | 38% | -0.240 | -0.48 to +0.02 | -0.53 to +0.08 | no | NO EDGE OUT OF SAMPLE |
| 2 | [deep_sweep](deep_sweep/README.md) | 73 | 34% | -0.298 | -0.53 to -0.06 | -0.59 to +0.02 | no | NO EDGE OUT OF SAMPLE |
| 3 | [deep_sweep_limit](deep_sweep_limit/README.md) | 76 | 33% | -0.306 | -0.54 to -0.07 | -0.59 to +0.01 | no | NO EDGE OUT OF SAMPLE |
| 4 | [trend_days](trend_days/README.md) | 9 | 56% | +0.123 | -0.62 to +0.94 | -0.80 to +1.16 | no | NOT ENOUGH EVIDENCE |

**Reading this:** with 4 strategies tested at once, one of them looking good by luck is likely. The corrected range widens each interval so that the chance of ANY lucky pass stays near 5%. Only a strategy whose corrected range is entirely above zero, with at least 30 trades, counts as evidence of an edge, and even then it should be confirmed on another period before real money.

## Your account, as the bot would trade it

All 4 strategies on ONE account, routed like the live bot: each strategy's setups that pass its own thresholds; when several fire on the same coin at the same bar, the highest score wins; then the account's limits (3 open, 6 per day, 2.0% daily loss, one trade per coin, cooldown after a stop-out). Sizing: 0.5% of equity at risk per trade. Starting equity 25,000.00.

![account equity](account.svg)

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 90 | 32% | 1.10 | -1.00 | -0.322 | 0.51 | -3,398.96 | -13.6% | 15.0% | -2.48 | -2.85 | 12.1 |

Skipped: cooldown after a stop-out: 237, already in a trade on the symbol: 1774, daily loss limit: 20, max trades per day: 67

**Trades by strategy (who won the routing):**

| Strategy | Trades | Net P&L |
|---|---|---|
| deep_sweep | 69 | -2,469.80 |
| confirmed_turn | 18 | -748.68 |
| deep_sweep_limit | 3 | -180.48 |

## Still different from live

- Bybit's own trades are replayed; the bot's live data can still miss or delay a few (reconnects, restarts).
- Order-book icebergs and options gamma are only available from the days the app has recorded them.
- Not simulated: news pauses, the Asia-session skip of Mle2 Maker, the warm-up after restarts, manual approvals. Limit entries assume a fill once the price trades through the bid (the queue position is unknown).
