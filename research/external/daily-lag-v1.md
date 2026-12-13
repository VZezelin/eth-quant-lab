# Daily interval continuation on ETH • registered 2026-12-13 UTC

Heston, Korajczyk and Sadka (2010), [Intraday Patterns in the Cross-Section of Stock Returns](https://www.kellogg.northwestern.edu/academics-research/research/detail/2010/intraday-patterns-in-the-cross-section-of-stock-returns/), consulted 2026-12-13. The authors report continuation across days at matching times in equities. This is a time-series adaptation to one cryptoasset. Repeated execution schedules could concentrate directional flow at recurring times. A changing schedule, weak signals relative to costs or simple market beta could defeat the rule.

One specification. For each scheduled ETHUSDT entry E at 00, 06, 12 or 18 UTC every calendar day, at E−1h use the last ten completed daily analogues. Compute the median of spot open(E−24d+6h) / open(E−24d) − 1 for integer d from 1 to 10 (24d denotes hours). Require all ten and positive traded volumes in each analogue including both endpoints. Trigger only if the median strictly exceeds 0.0033, the base round-trip USD-M friction before rounding. Use the same event in all three accounts. Six-hour targets join adjacent active blocks. No tuning or hour selection. Earliest routine fills are E and E+6h after the simulator delay. Project risk exits take precedence. No separate stops or take-profits.

This uses returns at noncontiguous daily lags. Session-v1 used an earlier interval of the same NYSE session. The flow family's time-of-day reference uses counts. Neither is this signal. The ten-day median and six-hour blocks are fixed design decisions for robustness to isolated jumps and tradable duration.

Development only, 2024-01-01 through 2024-03-31 UTC with warmup inside that quarter. See [Q1 execution](q1-execution.md). Flat at inception, USDT and spot ETH benchmarks. Three attempts, spot long and a matched USD-M long/short pair. Earliest common reservation 2026-12-15 UTC. No test without EXTERNAL_RESERVATION for daily-lag-v1. The worker alone charges outside_trials.

Reject nonpositive net, risk failures, nonpositive stressed net, insufficient observation frequency (20 actual spot closes in some trailing 30 days or 12 actual USD-M closes in 90 days), or failed statistical gates (adjusted p upper >= 0.05, nonpositive return lower bound, drawdown95 >= 14%). Surviving development requires full validation, independent control and new paper evidence. Previously seen data never counts as control.

With the latest combined post-reservation VALIDATION_RESULT trial count N (at least 51714) and no existing result, run from the root:

```sh
PYTHONPATH=worker python research/external/daily_lag_v1.py /tmp/oi-archive --trials N
```

Save complete JSON as daily_lag_v1.json. Retry only in the same reservation.
