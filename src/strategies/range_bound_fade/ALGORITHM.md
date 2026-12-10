# P09 · Range-Bound Fade

P09 seeks an inward rotation in a horizontal, two-sided market. An edge identifies the location. A failed excursion, rejection or reclaim supplies the timing. A close outside that continues to attract trading challenges the premise of the trade.

## Five setup families

| Family | What must happen |
|---|---|
| Box range | Repeated tests establish both boundaries. The edge rejection or rectangle sweep is measured against that existing structure. |
| Range failure | An attempted escape attracts insufficient follow-through and price returns inside. A failed auction and a failed extension of an earlier balance are examples. |
| Range-bound fade | The inward swing has independent confirmation, such as a second test, reversal after exhaustion, band re-entry or momentum recovery. |
| VWAP fade | Price is stretched away from traded value before turning inward, or the boundary reaction also takes back session VWAP. |
| Key level reclaim | A known support or resistance level is penetrated, then recovered. Separate the immediate wick reclaim from the quieter retest that follows it. |

## Entry method inventory

| Family | Distinct executable choices |
|---|---|
| Box range | Boundary rejection. The earlier explicit opening-replay path also supports a validated box sweep. |
| Range failure | Close outside followed by re-entry; recovery of the failed candle body on increased volume; failed auction outside the volume-profile value area followed by re-entry. |
| Range-bound fade | Separated double test; alternating upper/lower edge rotation; climactic reversal; high trading effort with limited price progress; Bollinger band re-entry; Bollinger W/M second test; RSI recovery from extreme; stochastic recovery from extreme; price/RSI divergence followed by a turn. |
| VWAP fade | Range-edge reaction with session VWAP reclaim/loss; VWAP deviation-band re-entry; rotation toward pre-probe VWAP following a dislocation. |
| Key level reclaim | Wick sweep and reclaim; lighter-volume sweep retest; rejection of a volume-profile value edge; failed five-minute opening-range extension; failed first-hour initial-balance extension; previous-session extreme re-entry; failed aged 20-session extreme; signed-volume absorption followed by an inward break. |

The five-minute and first-hour methods use the completed regular-session opening observations. The 20-session variant requires the previous extreme to have been established at least four trading sessions earlier. The volatility, momentum, session and footprint methods are explicit intraday research implementations. Chart patterns never establish a profitable threshold by themselves.

## Read the evidence in order

1. Measure the box from completed bars before the setup. Require separated tests of both edges. Reject severe directional drift and sustained acceptance at one edge. Record symbol, contract, session, formation window and rails.
2. Identify the candidate price sequence. A wick through support and a close above it is a spring-style entry. A close below followed by a later return is a different failure. A return on quieter volume to test the first sweep supplies a third entry. The bearish counterparts use resistance.
3. For a volatility or momentum setup, use dated historical bars to measure a Bollinger excursion, session VWAP deviation, RSI recovery or stochastic recovery. A band touch or an oversold oscillator alone cannot establish a range.
4. For auction setups, obtain volume by price and a timestamped history window. The value-area boundary and point of control are derived from that profile. A footprint setup needs signed buyer- and seller-initiated volumes at each price. Heavy selling concentrated near support, limited downside progress and a later break above the probe high support a long hypothesis. A volume bar by itself cannot establish which side initiated trades.
5. For a session-level setup, freeze the relevant five-minute opening range, first-hour balance, or previous completed session before testing a failed extension. The breakout attempt must actually fail. Distinguish such a fade from an opening-range breakout strategy.
6. Confirm an executable quote, objective, structural stop and sufficient reward after costs. Suppress conflicting directions. Persist fills, position quantity and exit state. A simulation exit may scale at the first objective and close the rest at the opposite rail, or exit earlier on range loss, stop or expiry.

## Example

A stock rotates between 20 and 21. It sweeps to 19.96 and closes at 20.05. Long eligibility still depends on the specified inward confirmation. If the stock subsequently trades at 20.12, a midpoint objective of 20.50 offers about 38 cents before costs. A fill of 20.34 leaves only 16 cents while increasing risk to the original stop. The same setup can be valid on the chart and unsuitable at the available fill.

## Research basis

* [StockCharts on Wyckoff springs, upthrusts and secondary tests](https://chartschool.stockcharts.com/table-of-contents/market-analysis/wyckoff-analysis-articles/the-wyckoff-method-a-tutorial)
* [StockCharts on Bollinger W-bottoms and M-tops](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-overlays/bollinger-bands)
* [StockCharts on oscillators in trading ranges](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/introduction-to-technical-indicators-and-oscillators)
* [Bookmap on absorption and exhaustion](https://bookmap.com/learning-center/en/supply-demand-setups/supply-demand-setups/absorption-exhaustion)
* [Cox and Peterson on equity reversals, liquidity and bid–ask bounce](https://onlinelibrary.wiley.com/doi/10.1111/j.1540-6261.1994.tb04428.x)

Thresholds and intraday entry rules are replay hypotheses. Tests with constructed data establish causal software behavior. An empirical assessment needs historical executable quotes, delistings, costs, and trading periods held out from parameter selection.
