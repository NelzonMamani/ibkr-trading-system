# Offline pairs walk-forward demo

From the repository root, run the reproducible synthetic example in your project virtual environment.

```powershell
python -m tools.p15_walk_forward --demo
```

To inspect or edit the normalized input in Windows PowerShell, write explicit UTF-8.

```powershell
python -m tools.p15_walk_forward --print-example | Set-Content -Encoding UTF8 p15-example.json
python -m tools.p15_walk_forward --input p15-example.json
```

The example is a complete JSON template. The accepted schema is
`p15.synthetic_walk_forward.v1`. Every run prints
`SYNTHETIC_OFFLINE_ONLY_NO_EMPIRICAL_PERFORMANCE`. Do not use this fixture adapter
to relabel real broker or vendor data. The adapter creates synthetic USD stock
receipts and assumes clean close-only OHLC bars. It never connects to TWS.

- Supply the calendar as synthetic session rows keyed by local date, following the template.
- Each fold contains timezone-aware selection and decision timestamps, a universe of distinct stock legs,
  entry and exit bid/ask quotes and displayed share sizes, and available stock locates.
- Each leg identifies its symbol, contract ID and independent formation and outcome records.
  Every record supplies a request ID, dispatch and completion times and ordered
  `[session_close_iso_timestamp, adjusted_close]` observations. Optional
  `factor` and `peers` use the same leg format.
- Configure method, family, integer left and right lots, fee in dollars per share
  and a positive fixed holding period in seconds. Exit quotes must be available
  at that horizon. Universe ranking uses at least 20 completed formation sessions.
- Results list every supplied fold. Only a completed hypothetical round trip
  produces cash P&L. An unresolved exit prevents new entries in subsequent folds.
  Logged model cash P&L includes spread crossing, commissions and estimated borrow.
