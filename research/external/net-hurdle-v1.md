# Net hurdle v1 · 13 December 2026

Original ETH Quant Lab design. One online forecast rule with three isolated directions. Register before computing model outputs. Prior trials remain rejected. Data source: https://github.com/binance/binance-public-data (consulted 2026-12-13). Joint signed flows, relative turnover, dislocation and activity enter a conditional **forward** return estimate. This differs from the existing ML family's static one-bar spot features and unconditional sign threshold. No previous trial or control outcomes are model features. Do not tune on this screen.

Use completed ETHUSDT UTC hours. Every 6h at hours opening 05,11,17,23, form a seven-element vector:
1. log spot close / spot close six hours ago
2. sum of squared hourly log close-to-close returns over six hours
3. spot signed taker share 2 * sum(buy base) / sum(base) - 1 over six hours
4. same USD-M signed share
5. USD-M close / spot close - 1
6. log ratio of trailing six-hour spot base volume to USD-M base volume
7. log ratio of trailing six-hour spot quote turnover per trade to the preceding six-hour value.

For a decision at index i, take only the past 360 scheduled samples j satisfying j+8 <= i. Label = log(spot open at j+8 / spot open at j+2), the forward six-hour displacement after execution delay. Drop any feature sample with missing input or zero USD-M volume in its six-hour window. Require 360 elapsed sample slots, >=350 usable training samples, and a complete decision vector. Standardize by training population moments (constant features map to zero). Clip feature z-scores to [-3,3], labels to +/-5%. Fit ridge with intercept unpenalized and penalty 36 on standardized slopes via centered cross-products. Fit anew on each strictly prior window. Signal if estimated log displacement exceeds 0.0048, the predeclared round trip spot stress cost in simple basis points. No other thresholds or fits. Hold for 6 hours, extend on repeat. Apply the same spot-derived signal to paired long and short on USD-M, even when estimated direction is positive. This is a test of a full strategy with causal rolling estimation, not a choice between learned versions.

Use short-horizon-v1 screen, charges, baselines, liquidity and risk controls exactly. All intervals start from blank history and flat positions. 2024 and January–September 2025 development. Require the 20-close rolling activity gate in each spot interval and the complete perpetual quarter gates even during model warmup. Only survivors continue to January–August 2026. All 3 attempts charged in the combined family (outside_trials 93 to 96). No control access. A successful screen only allows further evaluation under ordinary project quotas.
