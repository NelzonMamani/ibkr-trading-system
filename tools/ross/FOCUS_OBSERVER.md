# Ross P01 focus stream study

Use this separate Windows build after V5 finishes. Never run two observers on client 71.
Keep the original V5 package and all recordings. The new build retains the V5 lock,
PAPER account check, local port 7497, SDK verification and 15-minute archive layout.
Keep TWS Read-Only API enabled. No account orders or execution authority are added.

## Build and validate

From the repository root, supply the original extracted V5 folder and a new destination.

    python tools/ross/build_focus_observer.py C:\Ross\V5 C:\Ross\FocusStudy
    python -I C:\Ross\FocusStudy\Ross_Observer_focus.py --self-test

The launcher checks the new observer digest. The observer checks the original replay,
time zones and separate focus code archive. Run Start_Ross_Observer_focus.ps1 only
after the earlier observer exits. Keep all extracted files together. Windows, the
specified IBKR SDK and appropriate live market data permissions are required for capture.

## Evidence

The scanner's five highest ranks receive separate five-second TRADES subscriptions,
including extended hours. An unranked pin keeps its original V5 coverage. The study
limits new bar subscriptions to 20 per 601 seconds across reconnects in the process.
Fast rank turnover or data permission errors can leave coverage incomplete.
No volume scale is guessed. Startup uses consecutive stream bars only. The first
minute requires a full aligned minute and patterns may need longer warm-up.

Each completed ZIP contains focus_bars.jsonl alongside the original V5 reports.
Use connection_epoch and request_id together. A candle can span archive boundaries.
TRADES_5S preserves raw components. CLOSE_10S reports arrival lag. CHART_REVIEW
records the chart decision and completion clocks. REVIEW_BLOCKED, REVIEW_BUSY,
STALE_CLOSE, INVALID_BAR and IB_ERROR expose gaps. FRESH_BOOK_STUDY records the
first validated bid and ask observed after a chart review and whether the ask
exceeded the trigger. NO_FRESH_BOOK and SESSION_ENDED describe incomplete joins.
All rows have execution_allowed false. Historical replay remains separate.

Measure natural receipt delay, decision completion delay, missing slots and
post-trigger quote coverage before drawing conclusions. The rank study does not
certify selection, volume calibration, trading eligibility or a PAPER lifecycle.
