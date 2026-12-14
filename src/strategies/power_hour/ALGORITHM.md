# P07 · Power Hour

P07 seeks a directional continuation or expansion during the last hour of the US equity regular session. Its clock follows the actual exchange close, including shortened sessions. A busier close is common and does not by itself establish a trading opportunity.

## Four governing families

| Family | What triggers a candidate |
|---|---|
| Power hour expansion | A measured direction and participation signal, a resuming trend or a dated closing-imbalance signal is confirmed by continuous-market price. |
| Range expansion | Price leaves an observed range with evidence of expansion. The regular-session opening range, the balance before the final hour, and the final hour's own opening range describe different observations. |
| High of day break | An upside break clears the whole session's previously observed high. Its short mirror clears the prior session low for the day so far and is recorded as a key-level break. |
| Key level break | A known level gives way under repeated pressure, is broken and held, is successfully retested or is reclaimed with an observed session VWAP crossing. |

## Complete discovery inventory

| Family | Methods |
|---|---|
| Power hour expansion (16) | Persistent closing imbalance; growing closing imbalance; imbalance flip; ATR-distance clearance; break of the last five minutes before power hour; SPY first-half-hour carry to the close; individual-stock opening momentum carry; penultimate half-hour carry; relative leadership versus SPY; market-aligned late drive; rising participation; release from a quiet pre-hour squeeze; first pullback; parallel flag; measured second leg; same-clock volume surge. |
| Range expansion (7) | Rolling 20-minute channel break; wide-range volume break; power hour's own opening-five break; break of the preceding full hour's balance; failed opposite-edge break and expansion; tight shelf; converging pennant. |
| High of day break (1) | New session extreme with confirming late expansion. The canonical high-of-day trigger owns the upside; the downside mirror is routed as a key-level break. |
| Key level break (6) | Repeated boundary pressure; break and hold; break and retest; late recovery of the regular session's opening-five level; break of the prior completed session's extreme; full-session VWAP recovery. |

## Choosing an entry

1. Confirm the calendar, symbol, contract, session coverage and fresh two-sided quote. Use completed regular-session OHLCV bars. An early close moves the trading window forward; it does not create an extra afternoon session.
2. Establish the direction. The SPY first-half-hour research hypothesis measures from the previous close to the end of the opening half hour and evaluates a possible trade in the final half hour. A separate stock-specific method measures from today's open. Other choices use the preceding half-hour return, SPY-relative leadership, broad-market alignment and sustained volume. Stock-specific entry thresholds and stop rules are project assumptions.
3. Establish the price event. A late high, rising volume, a tight flag, a successful retest or a reclaim has a specific observation window. For a seasonality comparison, require a volume surge versus the same three minutes of the previous completed session with the same session length. Missing minutes, a wrong contract, an unverified close or a noncomparable shortened session invalidate this comparison.
4. For auction-informed setups, require exchange-specific timestamped observations: steady, growing or flipped imbalance; paired and unmatched quantities; and reference prices. The continuous market must confirm the move. These entries do not submit auction orders. Nasdaq's ordinary closing imbalance feed starts at 15:50 ET; a signal using those messages cannot enter an hour earlier.
5. The runner can evaluate all supported methods for the same instrument. It retains same-direction qualifying alternatives, ranks them by executable reward/risk, and abstains when qualified directions conflict.
6. Simulated entries fund whole shares and account for fees. Manage actual filled quantity through partial exits, structural failures, stops and time limits. Session-end liquidation remains due across restarts. A simulated exit needs an executable quote and available size; a deadline cannot guarantee a fill at the official close.

## Example

A stock's morning opening range peaked at 25.60. The stock rests under that level during the afternoon. The final hour opens and a separate five-minute range tops at 25.42. A move through 25.42 can trigger the late opening-five method while the 25.60 morning resistance remains overhead. A method explicitly keyed to the morning high must wait. A trade that fires late in the day must still have sufficient time, liquidity and reward left after fees.

## Evidence

* [Gao, Han, Li and Zhou, Market Intraday Momentum](https://www.sciencedirect.com/science/article/pii/S0304405X18301351). The empirical result concerns the S&P 500 ETF and the authors' historical sample. It does not establish a stock-by-stock edge for these execution rules.
* [NYSE trading and auction information](https://www.nyse.com/trade/trading-information).
* [Nasdaq opening and closing crosses](https://www.nasdaqtrader.com/Trader.aspx?id=OpenClose).
* [Flags and pennants](https://chartschool.stockcharts.com/table-of-contents/chart-analysis/chart-patterns/flag-pennant).

Evaluate net outcomes by entry method and minutes to close, with held-out dates, quote depth and realistic closing spreads. Keep regular and shortened days distinct. Offline fixtures verify the routing and management behavior.
