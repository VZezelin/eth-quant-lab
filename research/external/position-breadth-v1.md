# Position and account divergence • original ETH Quant Lab rule, 2026-12-13 UTC

Source of inputs [Binance USD-M metrics](https://data.binance.vision/?prefix=data/futures/um/daily/metrics/ETHUSDT/), ETHUSDT Q1 2024, checked on 2026-12-13. No account identities are used. In the published aggregate fields, an increasing position ratio alongside a decreasing account ratio could indicate concentration of long exposure. It could also reflect changes of cohort membership. These data cannot identify individual trades. This compares position and account breadth within the top-trader aggregates. It uses neither outstanding contract quantity nor turnover, spread, lagged prices or taker imbalance.

For a completed UTC hour ending T, read the row labeled T−10 minutes. Require positive finite unique samples in both series at all seven hourly labels through T−6h. Trigger when sum_toptrader_long_short_ratio is strictly above its value six hours earlier while count_toptrader_long_short_ratio is strictly below its value six hours earlier. No additional filter. Hold six hours, renewing on a fresh signal. No optimized thresholds, profit targets or stops. Execute market orders with the project's delay (scheduled open index +2) under [Q1 execution](q1-execution.md). No fills from the metrics. The historical timestamps do not prove actual publication latency. Any later admission would require an availability audit.

Same period, execution, benchmarks and gates as daily-lag-v1, without its daily clock. Preserve the OI study's ZIP hashes and UTC alignment. Reject before P&L below 99% joint coverage. Three hypotheses, one unleveraged spot long and a synchronized pair of separate USD-M long and short accounts. Development only. Earliest shared reservation 2026-12-15. Use the latest post-reservation VALIDATION_RESULT combined trials N (minimum 51717). Require the worker's matching EXTERNAL_RESERVATION and no existing result first.

```sh
PYTHONPATH=worker python research/external/position_breadth_v1.py /tmp/oi-archive --trials N
```

Without --trials, only audit coverage. Save complete screen and reasons as position_breadth_v1.json. A retry consumes no new attempts.

Pre-return input audit on 2026-12-13 found 2,173 usable simultaneous hh:50 samples out of 2,184. The 91 archive hashes match the OI audit.
