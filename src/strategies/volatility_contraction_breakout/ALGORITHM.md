# P13 Volatility Contraction Breakout

P13 looks for quieter trading followed by buying strong enough to clear a price level established before the breakout. Quiet trading alone gives no direction. The implemented replay is long-only and evaluates a completed one-minute bar during the opening session. Daily and weekly patterns supply the level. Their entries and exits use the same intraday clock.

## Setup inventory

The project registers six family IDs. A named variant refines the evidence within a family. A trigger specifies when the strategy can enter. Several variants may describe the same price move.

| Registered family | Measured replay choices | Buy trigger and structural risk |
| --- | --- | --- |
| Volatility contraction | Rectangle versus earlier mean range, nested inside bars, NR4, NR7, standalone inside day, inside-day NR4 and NR7 | Clear the frozen ceiling. The mother candle owns the nested intraday setup. For daily setups the previous completed day's high and low define the breakout and stop. |
| Volatility contraction | Progressive three-pullback VCP on daily bars, progressive one-minute VCP analogue, ascending triangle, bull pennant | Rising floors plus shrinking depth and selling volume qualify a VCP. A triangle requires approximately horizontal resistance. A pennant requires a preceding advance and converging bounds. Clear the appropriate pivot with volume, with protective risk at the qualifying floor. |
| Volatility contraction | Five-week flat base, three-weeks-tight | Aggregate complete exchange weeks. The flat base spans five completed weeks at most 15% deep. The tight-close variant tests three consecutive weekly close changes within 1.5%. Clear the base high. Current-week excursions can invalidate the frozen base. |
| Volatility squeeze | Bollinger BandWidth contraction and Bollinger-inside-Keltner compression | Measure bands using prior observations and confirm expansion through resistance. See the variant parameters and evidence recorded with each intent. |
| Compression coil | Progressively tightening horizontal box | Require non-increasing bar widths with net contraction, a bounded horizontal range and a confirmed rectangle break. A flat sequence alone fails this specific setup. |
| Tight flag | Narrow flag after an impulse | Break measured flag resistance. Flag support defines the structural stop. |
| Bull flag | Flag breakout, flag breakout-retest-reclaim | For a reclaim, first prove the initial break, then observe a separate quiet test of the pivot and a fresh recovery. A retest that loses the structure fails. |
| Range expansion | Bullish expansion after a squeeze in bar ranges | The breakout bar must expand against the preceding coil and clear its ceiling. A wide bar without the earlier contraction fails. |

## From observation to exit

1. Supply a typed candidate and an instrument-matched, fresh bid/ask and history receipt. Daily and weekly routes additionally require adjusted, consecutive completed exchange sessions known before the open.
2. Freeze the level using completed formation bars. For example, NR7 needs the last completed day strictly narrower than each of the preceding six. On the next session the replay requires a fresh move through its high with a rising volume bar. An earlier break or loss of the prior low disqualifies it.
3. Check quote quality and the decision clock. Buy at the modeled ask only after confirmation and with the bid above the pivot. Use the structural stop and a target equal to entry plus configured reward multiple times the entry-to-stop distance.
4. The replay can emit one entry per contract per session. A completed exit bar can stop the position, reach its target, fail the breakout on a close, reach the opening cutoff, or exhaust the configured hold. When the same bar hits both stop and target the replay takes the stop first.
5. The managed trade uses ordinary SIM risk and lifecycle components. Supplying a fixture or passing a deterministic regression test establishes software behavior. Historical out-of-sample results, automatic production scanner discovery, paper fills and live fills each require separate evidence. Paper, read-only and live mode currently decline these measured entries.

## Running the offline example

From the repository root with its test dependencies installed, run:

```powershell
python -m pytest -q tests/test_p13_offline_replay.py tests/test_volatility_contraction_replay.py
```

The example calls `replay_observation` in `src/strategies/volatility_contraction_breakout/offline_replay.py` with a normalized history receipt, quote, timezone-aware clock and ordered list of alternatives. Reuse one runner for chronological observations. The first qualifying variant owns the trade when definitions overlap.

## Research and definitions

- Toby Crabel's NR7 uses the daily high-to-low range, measured against six earlier sessions. [StockCharts NR7](https://chartschool.stockcharts.com/table-of-contents/trading-strategies-and-models/trading-strategies/narrow-range-day-nr7)
- BandWidth measures relative compression. Price direction is established by subsequent action. [StockCharts Bollinger Band Squeeze](https://chartschool.stockcharts.com/table-of-contents/trading-strategies-and-models/trading-strategies/bollinger-band-squeeze)
- Flags and pennants both require a preceding thrust. A flag has a channel, while a pennant converges. [StockCharts flags and pennants](https://chartschool.stockcharts.com/table-of-contents/chart-analysis/chart-patterns/flag-pennant)
- The five-week minimum and 15% maximum depth anchor the flat-base definition. The opening-session execution and time stop are project conventions. [Investor's Business Daily flat base guide](https://shop.investors.com/images/promotional/flat-b-b_112408.pdf)
