# P08 · Volatility Expansion

P08 seeks a directional move that has enough room left to trade after price variation increases. An expanding range measures activity. A close through a previously established level supplies direction. A breakout whose target has already traded, or whose remaining reward disappears at the executable quote, can be unsuitable even when it looks impressive on a chart.

## Setup families

| Family | What qualifies |
|---|---|
| Volatility expansion | An increase in true range, trading participation or realized price variation accompanies a directional break. Methods include ATR clearance, Keltner outer-band breakout, participation impulse, two-bar acceleration, a sustained variance transition, a confirmed full overnight gap, parallel bear-flag continuation and a measured second leg. |
| Range expansion | Price clears an independently defined boundary with expansion. Choices include the first five minutes, the first-hour initial balance, a session extreme, a rolling Donchian extreme, a wide high-volume bar, successive pressure, a break followed by acceptance, a break followed by a retest, an outside bar, failure at one edge followed by a break at the opposite edge, and an intraday breakaway gap that holds. |
| Compression coil | A narrow-range bar, inside bar, nested bars, successive contractions or converging pennant forms before the release. Combining an inside bar with an NR4 or NR7 condition is stricter than either alone. Preceding daily bars must be independently sourced for a daily signal. |
| Volatility squeeze | Distinguish exceptionally low Bollinger BandWidth, Bollinger Bands contained in a Keltner Channel, and true-range compression. Entry still requires a directionally confirmed release. |
| Tight flag | A qualifying impulse forms the pole. A tight shelf holds near its end and then breaks, or the flag edge briefly fails and is reclaimed before continuation. |
| Bull flag | An upward pole, controlled countertrend pullback and upside flag break. The software stores the bearish parallel-flag counterpart under volatility expansion. |

### Exact compression-coil menu

There are seven intraday coil releases: NR4, NR7, inside bar, inside NR4, inside NR7, nested inside bars, and progressive coil. Five next-session entries use the preceding completed daily formation: NR4 day, NR7 day, inside day, inside NR4 day and inside NR7 day. The thirteenth choice is a contracting pennant after a pole. NR4 and NR7 mean the narrowest high-to-low range among four and seven bars respectively. A daily pattern and a one-minute adaptation have different observation windows.

Across all six families the replay registry has 38 method identifiers. The bullish and bearish parallel flag entries have separate identifiers; the other 36 methods support both directions.

## From observation to a simulated exit

1. Bind the symbol, contract and exchange session to completed price/volume observations. Freeze the price level and comparison period before testing a breakout. Use same-instrument prior-session data where required.
2. Select a direction from a completed price break. A narrow-range day, squeeze or rise in realized variance can precede a move in either direction. A one-bar jump alone cannot meet the sustained variance-transition rule.
3. Confirm the bid/ask still supports the move. Compare distance to invalidation against the reward left at the tradable price; account for spread and fees. A chart's last price can overstate that reward.
4. Save the selected method and the qualifying alternatives. When signals point in opposite directions, defer the trade. Replay the actual simulated quantity and maintain it through partial fills and restarts.
5. For an empirical evaluation, reserve later periods and symbols for out-of-sample testing. Report results separately for direction, session, liquidity and method. Many of the hypotheses share bars and can qualify simultaneously.

## Example

A stock compresses between 20.00 and 20.40. A close above 20.40 on increasing volume can qualify a direct expansion. A retest method waits for another bar to defend 20.40. If the indicative target is 20.80 and the structural stop is 20.25, a tradable ask of 20.45 leaves 35 cents of reward and 20 cents of risk before fees. At 20.70 that becomes 10 cents of reward against 45 cents of risk.

## Sources

* [ChartSchool on Crabel's NR4 and NR7 patterns](https://chartschool.stockcharts.com/table-of-contents/trading-strategies-and-models/trading-strategies/narrow-range-day-nr7)
* [Bollinger BandWidth](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/bollinger-bandwidth) and [TTM Squeeze](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/ttm-squeeze)
* [True range](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/true-range) and [Keltner Channels](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-overlays/keltner-channels)
* [Flags and pennants](https://chartschool.stockcharts.com/table-of-contents/chart-analysis/chart-patterns/flag-pennant)
* [Realized variation measured using squared intraday log returns](https://academic.oup.com/rfs/article/31/7/2729/5001472)

The methods and thresholds are project research specifications. Synthetic tests establish how they behave under the stated inputs. Historical profitability and broker execution need separate evidence.
