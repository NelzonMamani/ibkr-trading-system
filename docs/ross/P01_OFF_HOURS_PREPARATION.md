# Ross P01 off-hours preparation • 22 December 2026

## Market availability and permissions

[NYSE Arca](https://www.nyse.com/trade/equities/extended-hours-trading) launched a 21:00–04:00 New York session on 6 December. [IBKR](https://investors.interactivebrokers.com/en/general/about/mediaRelations/12-17-26.php) announced weekend access for eligible securities on 17 December with TWS in beta. Neither announcement establishes API entitlement, instrument eligibility or reliable fills for this account. Keep the trading calendar, order routes and all risk gates unchanged.

## Engine 1 operating rules

The running Ross READ_ONLY orchestrator drives this work. No separate service, scheduled task, collector or login starts. A stopped process cannot collect. The first eligible cycle inside a window starts preparation immediately. Later cycles use the existing schedule.

| New York time | Action |
|---|---|
| Weekday 04:00–20:00 | Remember automatic focus, watchlist and ranked symbols from incoming scans. Ignore SPY and QQQ as float targets. |
| Regular close or configured early close | Recheck watch and focus names whose latest valid receipt predates the close. Repeated appearances or a price spike alone do not prove share issuance. |
| Overnight, weekends and configured holidays | Also check ranked and configured names with missing or older receipts. Four days is a working threshold to leave room before seven-day expiry. |
| 03:50 before the next business session | Stop initiating bulk calls. An in-flight lookup can finish. Pre-market and regular hours retain ordinary scanner discovery. |

Use America/New_York for DST. Configure MARKET_HOLIDAYS, MARKET_HALF_DAYS and MARKET_EARLY_CLOSE_TIME. Empty calendars give weekday defaults for preparation only.

The separate data/prep/ross_continuity.json stores symbol, latest observed date, best tier that date and best rank in tier. Keep at most 150 recent names across seven calendar days. Sort by tier, recency, rank and ticker. Include up to 15 remembered watch or focus names alongside configured preparation names. First deployment needs scanner observations or configured symbols. Friday cache cleanup does not remove the separate history.

The scanner float worker gives normal requests priority over pending bulk work. Check JSON and SQLite at dispatch. Try Yahoo before Finviz. Space bulk symbol attempts by at least five seconds per process. Pause that bulk provider for an hour on explicit denial or rate limiting and one minute on request or HTTP errors. Pauses reset on restart. Keep the old receipt on failure. The timestamp measures acquisition, not issuer publication. No new independent corroboration is inferred.

## Engines 2 and 3

Preparation cannot create a setup, change float thresholds, extend quote freshness or authorize an order. Require current scanner evidence, candle progression and fresh executable quotes as before. Keep overnight observations separate from regular-session volume comparisons.

## Validation

Run python -m unittest discover -s tests -p test_ross_session_preparation.py. Offline tests use temporary stores and mocked transports. The 21 December V5 replay covered 64 archives with 1,850 scan snapshots. Using the first five and fifteen ranks as proxies recovered 150 distinct cache checks and 15 preparation names after restart. These counts measure scheduling only. Measure real cache hits, provider errors and time to first qualified candidate in a future read-only session. PAPER_READY and LIVE_READY remain NO.
