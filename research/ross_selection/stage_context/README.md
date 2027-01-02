# Multi-timeframe stage context

Offline research helpers for receipt-known completed candle aggregation, price structure and anchored VWAP with explicit trade-notional evidence. No broker or order interface and no production admission changes. The normalized adapter deliberately uses first observed close as an open proxy because the normalized schema does not retain true opens or WAP; it reports a coherent observed-print VWAP subset rather than representing it as complete session VWAP. Missing intervals, late receipts, unmatched trade volume and partial coverage are not filled synthetically.

Synthetic tests cover timing, gaps, revisions, missing volume, future invariance and print coherence. Private replay reproduced 73,676 baseline outcome records and showed improved stage discrimination but did not establish profitability. No thresholds are approved for execution. Private data, forecasts and ledgers are excluded.
