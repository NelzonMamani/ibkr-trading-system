# P10 · Support/Resistance Channel

P10 asks what price does at a boundary established **before** the signal. A stock trading between two repeatedly visited levels offers different opportunities when it turns at the floor, escapes above the ceiling, or briefly escapes and falls back. Rising and falling channels add a fourth question: is the trend still reaching its far edge?

## Setup families and trading choices

| Canonical family | How to read it |
|---|---|
| Box range | Rejection at a tested shelf or a second separated test can start a rotation toward the other rail. A direct break from a completed overlapping box has its own existing replay path. |
| Key level reclaim | Watch whether an excursion outside the channel is rejected. Distinguish a same-bar wick sweep, a close outside followed by re-entry, a sweep followed by a quieter retest, and a boundary turn that also crosses session VWAP. |
| Key level break | Separate a direct break, a break after repeated pressure, a break followed by another outside close, a break and retest, and an intraday breakaway gap that holds. In a sloping channel, a break through the trend-side edge accelerates the move; a break through the other edge challenges it. Another choice requires a swing that falls short of its former edge and then crosses the channel midpoint. |
| Range expansion | Require participation and an expanding bar as price clears the edge. A marginal close outside has different evidence. |
| Weekly level interaction | Require the intraday action to coincide with a level established during the previous completed week. Independent prior-period data must identify the same instrument. |

An ABC continuation needs a measured A-to-B impulse, a distinct C pullback and a fresh break of B. Project the first impulse from C for the target; a failure of C invalidates the structure.

A role reversal is observable when old resistance holds as support after an upside break, or old support caps price after a downside break. A Wyckoff-style spring or upthrust describes a failed excursion. Recognizing that price sequence is a narrower claim than establishing a full accumulation or distribution phase.

## Decide where the boundaries came from

The geometry menu covers horizontal tested shelves, rising and falling parallel pivot channels, regression bands based on residual dispersion, Raff regression channels based on the furthest extreme, Donchian high/low channels, an average-true-range envelope, and Bollinger bands. Freeze formation data first and project inclined rails forward. A single high can set a Donchian boundary; a repeatedly defended horizontal ceiling needs separated observations. The ATR implementation uses a simple moving-average center.

Price evidence includes completed regular-session OHLCV bars, instrument identity and timestamps, and a fresh bid and ask. Additional filters may use daily or weekly highs and lows or floor pivots calculated from a completed prior period. A VWAP or EMA condition needs actual session history. These are additional reasons for an entry at a level, not separate positions.

## Example

A stock has traded several times near 20 support and 21 resistance. Price closes at 21.10. A direct-break rule can evaluate the executable quote now. A retest rule must wait. If a later bar tests 21 and finishes above it, that retest supplies an entry reference and an invalidation. If price instead closes back inside the box, a failed-break setup needs its own confirmation. An order sized at the ask may fail the minimum reward-to-risk requirement even when the last trade looks attractive.

Record the chosen family, construction method, side, trigger, stop and target. Size the simulated position against available funds and risk. Manage actual filled quantity through partial exits. For a valid rotation the opposite rail is a natural target; for a break a projected move can supply the objective. Distinguish a structural stop, a failed confirmation and an exit on time. Gaps and spreads can make the executable exit worse than the plotted stop.

## Research and evidence

* [StockCharts on parallel trendlines and a weakening channel](https://chartschool.stockcharts.com/table-of-contents/overview/technical-analysis-101/ta-101-part-9)
* [Fidelity on broken support becoming resistance](https://www.fidelity.com/bin-public/060_www_fidelity_com/documents/learning-center/040920_Getting-started-with-technical-analysis_v2.pdf)
* [Wyckoff Analytics on springs, upthrusts and subsequent tests](https://www.wyckoffanalytics.com/wp-content/uploads/2020/02/Wyckoff_Analytics_Wyckoff-Method_English.pdf)
* [StockCharts on Donchian boundaries](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-overlays/price-channels) and [Raff regression](https://chartschool.stockcharts.com/table-of-contents/chart-analysis/chart-annotation-tools/raff-regression-channel)
* [New York Fed study of intraday support and resistance in foreign exchange](https://www.newyorkfed.org/research/epr/00v06n2/0007osle.html)

These sources motivate testable setups. Deterministic simulation tests check the implementation. Evaluating a US equities trading edge requires historical bid/ask and price data, fees, realistic fills, time-separated holdouts and family-level results.

## Automatic SIM discovery

A ChannelDiscoveryCandidate supplies the bound session history, quote, minimum reward/risk and maximum holding time. The ordinary strategy runner evaluates all configured geometries and entry methods in both directions. It abstains on opposing directions. Among simultaneous same-direction candidates it selects the largest remaining executable reward per unit of risk, breaks ties deterministically, and records the qualifying choices. This ranking is a project assumption to test out of sample. ChannelResearchCandidate selects one method directly for controlled experiments.
