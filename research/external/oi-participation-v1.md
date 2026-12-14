# Open interest and spot participation v1 • 13 December 2026

Original ETH Quant Lab hypothesis. A contraction in outstanding ETH contracts during unusually spot-heavy trading may mark a transfer out of leveraged positions. Unlike cash_pressure, inventory_exit and basis_repair this uses the quantity of open contracts, not taker direction, a turnover anchor or a price spread. No optimization on prior results.

Sources checked 2026-12-13:
- https://data.binance.vision/?prefix=data/futures/um/daily/metrics/ETHUSDT/
- https://github.com/binance/binance-public-data
- https://github.com/binance/binance-public-data/issues/491 (timestamp ambiguity). The January 1, 2024 ETH file itself labels 00:00 through 23:55. Do not assume BTC labels or later archive conventions apply. Use UTC labels 10 minutes before the decision boundary. This leaves at least 5 minutes even for a start-labeled five-minute interval.

First gate only: UTC 2024-01-01 through 2024-03-31 inclusive, initially flat. One fixed hourly signal for ETHUSDT. For an hour ending at T, OI is sum_open_interest in native units at exactly T minus 10 minutes. Require valid positive OI at all four hourly samples T-3h through T and positive volumes throughout the lookback. No filling missing observations. Ignore ambiguous, duplicate, off-grid or invalid OI samples. Reject incomplete hourly price, mark or settlement series. Require at least 99% usable hourly OI timestamps over the quarter, otherwise record insufficient data and stop before computing returns.

Let share be the sum of spot base volume over the three completed hours ending T divided by the corresponding USD-M base volume. Trigger when OI is lower than three hours earlier and share exceeds the 75th percentile (linear interpolation) over the preceding 72 rolling shares excluding the current one. Hold six hours including the event bar, extend on repeat. No intraday, direction or duration selection. No price stops or targets beyond project risk policy.

Three attempts: one unleveraged spot long and identical-timing long and short on separate USD-M accounts. Use inventory_v1 replay with hourly delay (index +2), configured risk and liquidity guards, standard spot execution and stress, USD-M 10% cap, 10 bps commission plus 6.5 bps spread/slippage per side with tick rounding and official signed funding on the hourly opening mark proxy before fills. USDT cash and ETH hold benchmarks. Require strictly positive net, intact risk gates, at least 12 closed trades for each perpetual direction, positive stressed net and a 30-day window with >=20 closures on spot. A surviving side remains development-only pending the complete protocol, cumulative multiplicity, independent holdout and fresh paper evidence. Never inspect control data for this screen.

Reserve the three positions together in the next available shared daily quota, before any P&L calculation. No separate capacity. Maintain the aggregate correction, charging this batch once across restarts. A data audit and deterministic synthetic checks consume no extra hypotheses. No real orders.

## Decision on 14 December 2026 UTC

Reject all three directions. Railway recorded the reservation at 00:13:56 UTC with outside_trials 99. The last validation in bulk-1996907 recorded a combined count of 51,804 at 02:59:31 UTC. The frozen Q1 screen used that count and 2,173 of 2,184 OI samples (99.50%). See [the saved results](oi_participation_v1.json). After costs the spot trial lost 12.20%, USD-M long lost 3.84% and USD-M short lost 1.65%. All three also failed cost stress and statistical checks. Spot breached its risk guard. No control data was queried and no new account was opened. These three offline trials consume the existing reservation only.
