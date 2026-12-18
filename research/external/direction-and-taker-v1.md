# ETHUSDT research registration · 18 December 2026 UTC

Two independent hypotheses with one specification each. Reserve three slots per hypothesis from the shared queue starting 20 December UTC, after the previously queued studies. Only the worker charges these trials. Inputs are the twelve frozen public ETHUSDT archives for 2024 Q1 with warm-up entirely inside the quarter. Do not run until each matching EXTERNAL_RESERVATION is recorded and its JSON is absent from current main.

## direction-event-v1

Glattfelder, Dupuis and Olsen study changes of direction measured from running extrema. This adaptation tests continuation after an event at hourly resolution. Sources consulted 2026-12-18 include [the paper](https://arxiv.org/abs/0809.1040) and [a public implementation](https://github.com/nickchuisme/dc-framework/blob/main/directional_change.py). The threshold, market and expiry are lab choices. The reference extreme persists until a price event resets the state, unlike a fixed rolling high, a moving average or a fixed-lag return.

Initialize with the first spot close, seeking an upward change. In this state track the running minimum close. At the first close at least 1% above that low, trigger once, replace the extreme with that close and start tracking the running maximum. At the first close at least 1% below that maximum, reset to seeking an upward change from the current close. This downward change only rearms the detector. Skip zero volume and clear state on such an hour. No backdating the signal to the extreme.

## taker-price-split-v1

Original design, 2026-12-18. Market buys concentrated at higher prices on spot and lower prices on the contract could identify different timing of demand across venues. This tests price separation between aggressor sides inside each market. The inventory rules use volume shares, and vwap-convergence compares whole-market VWAPs. Data definitions come from [Binance Public Data](https://github.com/binance/binance-public-data). No identities or private trade data are needed.

For each market, sum taker-buy quote volume and divide by summed taker-buy ETH over the last three completed hours. Compute the seller VWAP analogously using total minus taker-buy on each field. Require positive buyer and seller quantities and notionals in each of those hours on both markets. Trigger if the spot buyer VWAP is at least 1.001 times its seller VWAP while the USD-M buyer VWAP is strictly below its seller VWAP. No direction or size inference from individual transactions.

## Common execution and decision

Use [Q1 execution](q1-execution.md) and q1_execution.screen. Direct spot long without borrowing and direct USD-M long plus a mirrored USD-M short in separate accounts on the same contract with identical ETH quantity and times. Signals last six hours, repeated events extend them. Filled at eligible opens after latency, normally indices t+2 to t+8. No discretionary stops, extra targets or threshold search. Apply ordinary guards, liquidity, tick rounding, fees, spread, slippage, signed funding before fills and the existing stress run. Compare to ETH and cash. Reject incomplete or risk-failing results, nonpositive base or stressed net, adjusted p upper >= .05, lower return <= 0, drawdown95 >= 14%, fewer than 20 actual spot closes in any trailing 30 days (maximum below 20) or fewer than 12 contract closes in the best 90 days. Save 30-day activity and cost components for every side. Survivors still require full validation, independent control and fresh paper evidence.

Use the latest combined post-reservation VALIDATION_RESULT count N with a floor of 52189 for direction-event-v1 and 52192 for taker-price-split-v1. Prior queued trials are included. Run PYTHONPATH=worker python research/external/direction_and_taker_v1.py STUDY /tmp/oi-archive --trials N. Save direction_event_v1.json or taker_price_split_v1.json exactly once. Retry only in the same reservation.
