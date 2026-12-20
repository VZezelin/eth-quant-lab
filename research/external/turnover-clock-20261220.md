# ETHUSDT registration · 20 December 2026 UTC

Two independent rules, one frozen specification each. Six hypotheses in total. The two spot longs use normal worker validation slots. The four USD-M hypotheses use one indivisible external reservation from 23 December UTC. Register all directions before market evaluation. No choice of hours or direction after seeing outcomes.

## Impact release

Adaptation of Amihud (2002), [Illiquidity and stock returns](https://doi.org/10.1016/S1386-4181(01)00024-6), consulted 20 December 2026. Use the absolute return per unit of quote turnover as an impact proxy. The split by direction, hourly frequency and trading rule are original. This estimates a direction-specific cost of moving price, distinct from volume share, net momentum or a two-bar spread estimator.

For each completed ETHUSDT spot hour calculate simple close return r and I = abs(r) / hourly quote turnover. In the preceding 24 hours excluding the signal hour require at least four strictly positive and four strictly negative returns. Trigger when mean I for up hours exceeds 1.5 times mean I for down hours, the preceding return was negative and the current return is positive. The hypothesis is that a recovery may persist if a unit of turnover has recently moved the market more on advances than declines.

## Volume clock

Original ETH Quant Lab design, 20 December 2026. A large fraction of daily business during a price recovery may indicate inventory changing hands after a decline. Count the most recent six closed hours' USDT turnover as a fraction of the most recent 24 hours' USDT turnover. Trigger on crossing from strictly below 0.5 to at least 0.5 while the six-hour close return is positive and the 24-hour close return is negative. The signal measures a change of concentration in trading time, distinct from a single high-volume candle, absolute trade counts or a fixed time of day.

## Execution and gates

Require continuous data and positive finite quote turnover throughout each relevant window. Hold the target for six hourly bars, extending on new signals. Spot is ETH or USDT without borrowing. Apply the standard worker strategy allocation, cost stress, risk limits, latency and three forward validation windows with the existing embargo, benchmarks and combined trial correction. The worker's fixed 5/7-hour neighbors are robustness checks only. Keep the activity gate of at least 20 observed closures in a trailing month, stress and walk-forward checks, positive lower bound, adjusted p below .05 and drawdown limits. Independent control and fresh paper evidence are mandatory.

For each spot event also test a matched long and short on the same ETHUSDT USD-M contract in Q1 2024 development. Two independent pairs. Apply q1_execution.matched, two-row delayed opens, equal size capped at 10%, fees, spread, slippage, rounding, signed funding and normal guards. No extra stops. Record ETH and cash benchmarks, all costs, risk, and best 30/90 day frequency. Reject missing data, risk failure, fewer than 12 closures in 90 days, nonpositive base or stressed return, nonpositive lower return, drawdown95 at least 14% or adjusted p upper at least .05. Report whether 20 closes in 30 days were feasible. No automatic promotion.

Only after EXTERNAL_RESERVATION turnover-clock-pairs-v1 and absence of turnover_clock_pairs_v1.json on main, run PYTHONPATH=worker python research/external/turnover_clock_pairs_v1.py /tmp/oi-archive --trials N with the latest post-reservation VALIDATION_RESULT trials, at least 52388. Record the output and rejection reasons. The worker already counts each spot candidate on validation. The offline run only evaluates the four contract sides. Reuse the reservation on retry.
