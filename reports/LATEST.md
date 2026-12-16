# Strategy search · BTCUSDT, ETHUSDT

## In plain words

**Nothing worth trading was found.**
It tried 4,000 combinations of settings for 2 strategy type(s) on BTC and ETH (2023-01-18 to 2025-06-20).

**If each type is re-tuned on the past and then traded on the next months:**

| Strategy type | Trades | Per trade | Verdict |
|---|---|---|---|
| Range trading | 132 | −0.02R | About break-even |
| Stretch from average | 142 | −0.05R | About break-even |

- **Why the rest were thrown out:** lost money after fees (921), too few trades to judge (681), losses piled up too deep (196).
- **What to do:** Don't tune this idea further: try a different kind of strategy, or wait for new data to test on.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Data:** 2023-01-18 → 2026-01-01 · **Development:** 2023-01-18 → 2025-06-20 · **Locked holdout vault:** 2025-06-20 → 2026-01-01 · **Generated:** 2026-12-16 11:55 UTC · config `1c8b7adb7425`

## Verdict: NO STRATEGY SURVIVED: nothing found that holds up out of sample.

4,000 parameter sets tried across 2 families (5 walk-forward folds, 3-day embargo). 114 went out of sample, 0 reached the robustness stage, 0 survived it, 0 passed the holdout vault.

## Walk-forward procedure (each fold's best training trial on its next window)

If optimizing on the past and trading the next period worked, these would be positive.

| Family | OOS trades | Expectancy (R) | Win rate | Net % | Max DD % | Profitable folds |
|---|---|---|---|---|---|---|
| vwap_stretch | 142 | -0.05 | 0.63 | -3.4 | 5.8 | 1/5 |
| range_trade | 132 | -0.02 | 0.39 | -2.1 | 11.8 | 2/5 |


## Best candidates out of sample (before the robustness stage)

| Candidate | IS trades | IS exp | OOS trades | OOS exp | OOS DD % | DSR | Consistency | Rejected |
|---|---|---|---|---|---|---|---|---|
| vwap_stretch-d54c2ee9bf-f4 | 47 | 0.31 | 15 | 0.18 | 0.5 | 0.94 | 1.00 | fewer than 100 out-of-sample trades |
| vwap_stretch-c599e510ed-f4 | 43 | 0.31 | 13 | 0.17 | 0.5 | 0.75 | 1.00 | fewer than 100 out-of-sample trades |
| vwap_stretch-ed7e80f5c4-f4 | 43 | 0.33 | 13 | 0.20 | 0.5 | 0.73 | 1.00 | fewer than 100 out-of-sample trades |
| vwap_stretch-74d9e09503-f4 | 49 | 0.30 | 14 | 0.15 | 0.5 | 0.74 | 1.00 | fewer than 100 out-of-sample trades |
| vwap_stretch-0668bb9cbc-f4 | 40 | 0.32 | 12 | 0.19 | 0.5 | 0.56 | 1.00 | fewer than 100 out-of-sample trades |
| vwap_stretch-74e029e0cc-f4 | 48 | 0.31 | 17 | 0.15 | 1.0 | 0.52 | 1.00 | fewer than 100 out-of-sample trades |
| vwap_stretch-07fc83ca49-f4 | 46 | 0.31 | 15 | 0.13 | 1.0 | 0.45 | 1.00 | fewer than 100 out-of-sample trades |
| vwap_stretch-ed3ebec059-f4 | 46 | 0.32 | 13 | 0.09 | 0.7 | 0.35 | 1.00 | fewer than 100 out-of-sample trades |
| vwap_stretch-6cd4576e85-f4 | 47 | 0.31 | 14 | 0.07 | 0.8 | 0.31 | 1.00 | fewer than 100 out-of-sample trades |
| vwap_stretch-eb2309bc11-f4 | 47 | 0.31 | 14 | 0.06 | 0.8 | 0.30 | 1.00 | fewer than 100 out-of-sample trades |


## Rejection summary

| Stage | Reason | Count |
|---|---|---|
| 1 (training) | negative expectancy after fees | 921 |
| 1 (training) | too few training trades | 681 |
| 1 (training) | training drawdown cap | 196 |
| 2-3 (out of sample) | fewer than 100 out-of-sample trades | 91 |
| 2-3 (out of sample) | in-sample to out-of-sample decay above 50% | 19 |
| 2-3 (out of sample) | out-of-sample drawdown above 15% | 4 |


## Folds

| Fold | Train | Out of sample |
|---|---|---|
| 0 | 2023-01-18 → 2023-09-12 | 2023-09-15 → 2024-01-21 |
| 1 | 2023-01-18 → 2024-01-18 | 2024-01-21 → 2024-05-28 |
| 2 | 2023-01-18 → 2024-05-25 | 2024-05-28 → 2024-10-03 |
| 3 | 2023-01-18 → 2024-09-30 | 2024-10-03 → 2025-02-08 |
| 4 | 2023-01-18 → 2025-02-05 | 2025-02-08 → 2025-06-20 |


## Bar simulator vs tick simulator

The same standard-strategy setups simulated on the recorded 15-second bars and tick by tick during the replay:

| matched setups | mean R tick | mean R bars | mean abs diff R | correlation | same win/loss |
|---|---|---|---|---|---|
| 6854 | -0.236 | -0.234 | 0.029 | 0.999 | 1.000 |


## Data integrity

- duplicate bars: 2,454
- malformed bars: 0
- zero value bars: 0
- gaps: 0
- duplicate setups: 0
- setups outside bars: 0
- setups blocked after gap: 0

## Method

- Costs: maker 0.020%, taker 0.055%, half-spread 0.010%, slippage 0.030% x (1 + 0.5 x max(0, ATR / median ATR - 1)), funding 0.010% per 8 h (configured).
- Risk: 0.5% per trade (fixed_fractional), max 3 open, 2 per correlated cluster, 2% daily loss stop, leverage <= 3x, notional <= 1% of the hour's traded value.
- Funnel: 2000 trials per family (lhs exploration then tpe), top 5% out of sample, top 25 stress-tested. Hard disqualifiers: OOS drawdown > 15%, < 100 OOS trades, decay > 50%, negative at 1.5x costs, plateau or Monte Carlo failure.
- Composite: 0.25 x sortino_calmar, 0.25 x dsr, 0.2 x consistency, 0.15 x plateau, 0.15 x expectancy_pf.

Files: [trials.csv](20261216-1153-search-mean_reversion/trials.csv), [leaderboard.json](20261216-1153-search-mean_reversion/leaderboard.json).
