# Strategy search · BTCUSDT, ETHUSDT

## In plain words

**Nothing safe to trade.** The best one passed most tests but lost money in the final check on data it had never seen.
It tried 12,000 combinations of settings for 6 strategy type(s) on BTC and ETH (2023-01-18 to 2025-06-20).

**If each type is re-tuned on the past and then traded on the next months:**

| Strategy type | Trades | Per trade | Verdict |
|---|---|---|---|
| Dips in an uptrend | 87 | −0.01R | About break-even |
| Sweep and reclaim | 44 | −0.02R | About break-even |
| Back into value | 80 | −0.04R | About break-even |
| Wait for the turn | 163 | −0.07R | Loses |
| Absorption | 62 | −0.29R | Loses |
| Limit-order reversal | 91 | −0.38R | Loses |

- **Closest: Wait for the turn.** 103 test trades at +0.19R; on the final unseen period 46 trades at −0.18R (failed).
- **Why the rest were thrown out:** too few trades to judge (2,976), lost money after fees (1,502), losses piled up too deep (306).
- **What to do:** Don't tune this idea further: try a different kind of strategy, or wait for new data to test on.

_R = what one trade risks (the stop-loss distance; 0.5% of the account in these tests). −0.25R means a trade lost a quarter of what it risked, on average._

<!-- details -->

## Details

**Data:** 2023-01-18 → 2026-01-01 · **Development:** 2023-01-18 → 2025-06-20 · **Locked holdout vault:** 2025-06-20 → 2026-01-01 · **Generated:** 2026-12-16 11:43 UTC · config `e4a89b4486ce`

## Verdict: 1 candidate(s) survived validation but FAILED the locked holdout vault: do not trade them.

12,000 parameter sets tried across 6 families (5 walk-forward folds, 3-day embargo). 374 went out of sample, 7 reached the robustness stage, 1 survived it, 0 passed the holdout vault.

The holdout vault was evaluated once, by this run (logged in the vault audit).

## Survivors

| Strategy | Score | IS exp (R) | OOS trades | OOS exp (R) | OOS PF | OOS max DD % | DSR | Plateau | MC 95% DD % | Holdout trades | Holdout exp (R) | Holdout |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| confirmed_turn-a122da2aa4-f0 | 0.45 | 0.26 | 103 | 0.19 | 1.50 | 3.6 | 0.09 | 0.67 | 5.0 | 46 | -0.18 | FAIL |


### confirmed_turn-a122da2aa4-f0

```json
{
 "confirm": "30m",
 "min_score": 0.5126929976395057,
 "stop_buffer_atr": 0.3811051446654294,
 "target_r": 1.5275159660924031,
 "trail_atr": 2.5890607582099054
}
```

Regimes (out of sample):

| Regime | trades | net_return_pct | win_rate | max_dd_pct |
|---|---|---|---|---|
| trending | 56 | 10.14 | 0.66 | 2.64 |
| ranging | 47 | -0.14 | 0.43 | 5.95 |
| high_vol | 95 | 8.60 | 0.56 | 3.61 |
| low_vol | 8 | 1.41 | 0.50 | 0.73 |

Stress: cost x1.5: 0.17R, cost x2: 0.15R, entry delay 1 bar: 0.19R

## Walk-forward procedure (each fold's best training trial on its next window)

If optimizing on the past and trading the next period worked, these would be positive.

| Family | OOS trades | Expectancy (R) | Win rate | Net % | Max DD % | Profitable folds |
|---|---|---|---|---|---|---|
| sweep_reclaim | 44 | -0.02 | 0.41 | -0.6 | 5.9 | 3/5 |
| confirmed_turn | 163 | -0.07 | 0.45 | -6.1 | 12.2 | 2/5 |
| absorption | 62 | -0.29 | 0.32 | -8.6 | 11.0 | 1/5 |
| value_reclaim | 80 | -0.04 | 0.44 | -1.9 | 7.2 | 1/5 |
| maker_reversal | 91 | -0.38 | 0.32 | -16.0 | 16.1 | 0/5 |
| trend_aligned | 87 | -0.01 | 0.44 | -0.4 | 6.1 | 3/5 |


## Best candidates out of sample (before the robustness stage)

| Candidate | IS trades | IS exp | OOS trades | OOS exp | OOS DD % | DSR | Consistency | Rejected |
|---|---|---|---|---|---|---|---|---|
| trend_aligned-f514fc0c34-f4 | 43 | 0.21 | 9 | 0.93 | 0.5 | 0.92 | 1.00 | fewer than 100 out-of-sample trades |
| absorption-fdc9d36b27-f4 | 41 | 0.20 | 10 | 1.00 | 0.5 | 0.86 | 1.00 | fewer than 100 out-of-sample trades |
| absorption-06b60a9faf-f4 | 41 | 0.20 | 11 | 0.82 | 1.1 | 0.70 | 1.00 | fewer than 100 out-of-sample trades |
| absorption-cf6647e927-f4 | 41 | 0.22 | 11 | 0.80 | 1.1 | 0.70 | 1.00 | fewer than 100 out-of-sample trades |
| absorption-34d7c90983-f4 | 41 | 0.18 | 11 | 0.82 | 1.1 | 0.70 | 1.00 | fewer than 100 out-of-sample trades |
| absorption-b3a148bfaf-f4 | 41 | 0.20 | 11 | 0.81 | 1.1 | 0.70 | 1.00 | fewer than 100 out-of-sample trades |
| absorption-a60d613469-f4 | 41 | 0.18 | 11 | 0.80 | 1.1 | 0.70 | 1.00 | fewer than 100 out-of-sample trades |
| value_reclaim-f500062a9d-f4 | 41 | 0.14 | 6 | 0.63 | 0.1 | 0.63 | 1.00 | fewer than 100 out-of-sample trades |
| trend_aligned-2116ed45cd-f4 | 43 | 0.18 | 6 | 0.76 | 0.3 | 0.44 | 1.00 | fewer than 100 out-of-sample trades |
| trend_aligned-14fef12e9e-f4 | 50 | 0.24 | 7 | 0.59 | 0.5 | 0.41 | 1.00 | fewer than 100 out-of-sample trades |


## Rejection summary

| Stage | Reason | Count |
|---|---|---|
| 1 (training) | too few training trades | 2976 |
| 1 (training) | negative expectancy after fees | 1502 |
| 1 (training) | training drawdown cap | 306 |
| 2-3 (out of sample) | fewer than 100 out-of-sample trades | 296 |
| 2-3 (out of sample) | in-sample to out-of-sample decay above 50% | 56 |
| 2-3 (out of sample) | out-of-sample drawdown above 15% | 15 |
| 2-3 (out of sample) | clone of confirmed_turn-a122da2aa4-f0 (daily returns correlated > 0.70) | 6 |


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

Files: [trials.csv](trials.csv), [leaderboard.json](leaderboard.json).
