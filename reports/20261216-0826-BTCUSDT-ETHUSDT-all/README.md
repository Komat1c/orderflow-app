# Backtest: all strategies · BTCUSDT, ETHUSDT

## In plain words

**None of the 16 strategies made money reliably.** Tested on BTC, ETH, 2026-10-17 to 2026-12-15.

| Strategy | Trades | Per trade | Verdict |
|---|---|---|---|
| Conservative | 1 | +4.31R | Too few trades |
| Quick exit | 1 | +3.87R | Too few trades |
| Value Reclaim | 1 | +2.63R | Too few trades |
| Standard | 2 | +1.81R | Too few trades |
| Exhaustion | 2 | +1.65R | Too few trades |
| MLE 2.0 Maker | 5 | +1.18R | Too few trades |
| Active Reversal | 9 | +0.94R | Too few trades |
| 7-day lows only | 4 | +0.82R | Too few trades |
| Absorption | 5 | +0.70R | Too few trades |
| Confluence | 1 | +0.62R | Too few trades |
| Deep Sweep | 10 | +0.45R | Too few trades |
| Fast Test | 17 | +0.15R | Too few trades |
| Buying tail | 17 | +0.08R | Too few trades |
| Gamma Support | 0 | – | Too few trades |
| Delta Divergence | 13 | −0.09R | Too few trades |
| Deep sweep + absorption | 2 | −0.25R | Too few trades |

**As the bot would trade them with your account settings:** no trades (reason: the smallest BTC or ETH order costs more than your maximum order value).

**What to do:** Don't trade any of them with real money.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Period evaluated:** 2026-10-17 → 2026-12-15 (Cairo sessions) · **Generated:** 2026-12-16 08:57 UTC

16 strategies scored on **the same replay** of every real trade (each also has its own full report: tap its name).

## Result: None of the 16 strategies shows an edge after correcting for 16 tests.

| # | Strategy | OOS trades | Win rate | Expectancy (R) | 95% range | Range corrected for 16 tests | Edge after correction | Verdict |
|---|---|---|---|---|---|---|---|---|
| 1 | [conservative](conservative/README.md) | 1 | 100% | +4.306 | n/a | n/a | no | NOT ENOUGH EVIDENCE |
| 2 | [quick_exit](quick_exit/README.md) | 1 | 100% | +3.873 | n/a | n/a | no | NOT ENOUGH EVIDENCE |
| 3 | [value_reclaim](value_reclaim/README.md) | 1 | 100% | +2.634 | n/a | n/a | no | NOT ENOUGH EVIDENCE |
| 4 | [standard](standard/README.md) | 2 | 100% | +1.813 | +0.62 to +3.01 | +0.62 to +3.01 | no | NOT ENOUGH EVIDENCE |
| 5 | [exhaustion](exhaustion/README.md) | 2 | 50% | +1.653 | -1.00 to +4.31 | -1.00 to +4.31 | no | NOT ENOUGH EVIDENCE |
| 6 | [mle2_maker](mle2_maker/README.md) | 5 | 80% | +1.176 | -0.24 to +3.01 | -0.76 to +3.62 | no | NOT ENOUGH EVIDENCE |
| 7 | [active_reversal](active_reversal/README.md) | 9 | 67% | +0.943 | -0.27 to +2.52 | -0.66 to +3.43 | no | NOT ENOUGH EVIDENCE |
| 8 | [seven_day_low](seven_day_low/README.md) | 4 | 25% | +0.821 | -1.00 to +4.46 | -1.00 to +6.28 | no | NOT ENOUGH EVIDENCE |
| 9 | [absorption](absorption/README.md) | 5 | 60% | +0.700 | -0.67 to +2.14 | -1.00 to +3.02 | no | NOT ENOUGH EVIDENCE |
| 10 | [confluence](confluence/README.md) | 1 | 100% | +0.617 | n/a | n/a | no | NOT ENOUGH EVIDENCE |
| 11 | [deep_sweep](deep_sweep/README.md) | 10 | 60% | +0.449 | -0.35 to +1.31 | -0.70 to +1.69 | no | NOT ENOUGH EVIDENCE |
| 12 | [fast_test](fast_test/README.md) | 17 | 41% | +0.151 | -0.54 to +0.92 | -0.80 to +1.36 | no | NOT ENOUGH EVIDENCE |
| 13 | [buying_tail](buying_tail/README.md) | 17 | 35% | +0.076 | -0.60 to +0.87 | -0.90 to +1.29 | no | NOT ENOUGH EVIDENCE |
| 14 | [gamma_support](gamma_support/README.md) | 0 | n/a | n/a | n/a | n/a | no | NOT ENOUGH EVIDENCE |
| 15 | [delta_divergence](delta_divergence/README.md) | 13 | 31% | -0.095 | -0.89 to +1.15 | -1.00 to +2.02 | no | NOT ENOUGH EVIDENCE |
| 16 | [deep_sweep_absorption](deep_sweep_absorption/README.md) | 2 | 50% | -0.253 | -1.00 to +0.49 | -1.00 to +0.49 | no | NOT ENOUGH EVIDENCE |

**Reading this:** with 16 strategies tested at once, one of them looking good by luck is likely. The corrected range widens each interval so that the chance of ANY lucky pass stays near 5%. Only a strategy whose corrected range is entirely above zero, with at least 30 trades, counts as evidence of an edge, and even then it should be confirmed on another period before real money.

## Your account, as the bot would trade it

All 16 strategies on ONE account, routed like the live bot: each strategy's setups that pass its own thresholds; when several fire on the same coin at the same bar, the highest score wins; then the account's limits (3 open, 6 per day, 2.0% daily loss, one trade per coin, cooldown after a stop-out). Sizing: fixed order value 5–10 USD per trade (scaled by setup quality, Bybit lot sizes). Starting equity 91.41.

![account equity](account.svg)

| Trades | Win rate | Avg win (R) | Avg loss (R) | Expectancy (R) | Profit factor | Net P&L | Return | Max drawdown | Sharpe | Sortino | Avg hold (h) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | 0% | 0.00 | 0.00 | 0.000 | n/a | +0.00 | +0.0% | 0.0% | n/a | n/a | 0.0 |

Skipped: smallest order above the max order value: 687

**Trades by strategy (who won the routing):**

_none_

## Still different from live

- The replay uses Binance trades; the bot watches Bybit (prices track closely, the individual trades differ).
- Order-book icebergs and options gamma are only available from the days the app has recorded them.
- Not simulated: news pauses, the Asia-session skip and maker (limit) entries of Mle2 Maker, the warm-up after restarts, manual approvals.
