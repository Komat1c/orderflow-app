# Backtest: all strategies · BTCUSDT

## In plain words

**None of the 4 strategies made money reliably.** Tested on BTC, 2024-01-10 to 2024-01-12 (Bybit trades).

| Strategy | Trades | Per trade | Verdict |
|---|---|---|---|
| Deep Sweep | 0 | – | Too few trades |
| Deep sweep, limit entry | 0 | – | Too few trades |
| Wait for the turn | 0 | – | Too few trades |
| Trend days only | 0 | – | Too few trades |

**As the bot would trade them with your account settings:** no trades (reason: no setups).

**What to do:** Don't trade any of them with real money.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2024-01-10 → 2024-01-12 (Cairo sessions) · **Generated:** 2026-12-16 06:59 UTC

4 strategies scored on **the same replay** of every real trade (each also has its own full report: tap its name).

## Result: None of the 4 strategies shows an edge after correcting for 4 tests.

| # | Strategy | OOS trades | Win rate | Expectancy (R) | 95% range | Range corrected for 4 tests | Edge after correction | Verdict |
|---|---|---|---|---|---|---|---|---|
| 1 | [deep_sweep](deep_sweep/README.md) | 0 | n/a | n/a | n/a | n/a | no | NOT ENOUGH EVIDENCE |
| 2 | [deep_sweep_limit](deep_sweep_limit/README.md) | 0 | n/a | n/a | n/a | n/a | no | NOT ENOUGH EVIDENCE |
| 3 | [confirmed_turn](confirmed_turn/README.md) | 0 | n/a | n/a | n/a | n/a | no | NOT ENOUGH EVIDENCE |
| 4 | [trend_days](trend_days/README.md) | 0 | n/a | n/a | n/a | n/a | no | NOT ENOUGH EVIDENCE |

**Reading this:** with 4 strategies tested at once, one of them looking good by luck is likely. The corrected range widens each interval so that the chance of ANY lucky pass stays near 5%. Only a strategy whose corrected range is entirely above zero, with at least 30 trades, counts as evidence of an edge, and even then it should be confirmed on another period before real money.

## Your account, as the bot would trade it

All 4 strategies on ONE account, routed like the live bot: each strategy's setups that pass its own thresholds; when several fire on the same coin at the same bar, the highest score wins; then the account's limits (3 open, 6 per day, 2.0% daily loss, one trade per coin, cooldown after a stop-out). Sizing: 0.5% of equity at risk per trade. Starting equity 25,000.00.

![account equity](account.svg)

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | 0% | 0.00 | 0.00 | 0.000 | n/a | +0.00 | +0.0% | 0.0% | n/a | n/a | 0.0 |

Skipped: none

**Trades by strategy (who won the routing):**

_none_

## Still different from live

- Bybit's own trades are replayed; the bot's live data can still miss or delay a few (reconnects, restarts).
- Order-book icebergs and options gamma are only available from the days the app has recorded them.
- Not simulated: news pauses, the Asia-session skip of Mle2 Maker, the warm-up after restarts, manual approvals. Limit entries assume a fill once the price trades through the bid (the queue position is unknown).
