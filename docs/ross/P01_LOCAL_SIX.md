# Ross P01 offline validation • 22 December 2026

Local checkpoint against d9f655225d112c5cf6e961aa941c1c1415383e80. Offline analysis only. No broker connection, order or deployment. The source overlay is for review against this revision only. Do not install it into a running collector.

## Reproduction

Use the repository test environment. Run python -m pytest -q tests/test_ross_session_statistics.py tests/test_ross_volume_review.py tests/test_ross_exit_comparison.py tests/test_ross_natural_review.py tests/test_ross_focus_handoff.py. Run python -m tools.ross.review_sessions --prior-sessions prior.json capture.zip with additional paths separated by spaces. Supply the prior exchange date per New York trading date. The CLI prints JSON. Rebuild from the complete archive set each time. Exact duplicate hashes are skipped and overlapping heartbeat seconds are rejected. Each 4h bundle is checked against its manifest.

## Interpretation

1. Volume uses complete contiguous minute prefixes within the phase and decimal daily totals. RTH cumulative volume divided by mean full-day volume for 20 observed prior sessions is a research ratio. The separate phase comparison requires matching elapsed minutes on all 20 dates for the same symbol and contract. It cannot establish corporate-action comparability or native tick units. Independent share validation uses the existing TWS comparison verifier. No scale guessing. Nominal clocks require separate checks on early closes.
2. Activity uses consecutive, complete 30-second intervals within one chart subscription. Zero prior volume gives an undefined ratio. Changes are in recorded units. Overlapping windows are correlated. Spread in basis points is 10,000 times ask minus bid divided by midpoint. Book freshness alone does not establish executable size.
3. Compare V7.3 projected prices, sizes, stream, epoch, timestamps and request identity to the callback journal. Counters reflect sample freshness. Compare paired_with_trade to fresh_books_with_trade in the same session. Legacy archives contain no secondary callbacks.
4. Spread trial is opt-in for direct SIM only. Require two consecutive fresh observations at a spread at least the maximum of two cents, twice entry spread and half initial risk. Existing protective stops retain precedence. No return comparisons on incomplete, blocked or gapped paths.
5. Daily and cumulative views group by New York trading day, build and phase. Percentages use total eligible observations. Sample counts are not independent trades. Verify on additional days before assessing stability.
6. Natural events use the original chart request and decision clock. A trigger is distinct from a completed SIM lifecycle. Missing prior selection evidence, late quotes and incomplete exits are retained. Direct SIM rows are never natural proof. Validation is segment-local and does not infer fills across missing windows.

## Remaining release gates

Require further V7.3 paired-receipt evidence, independent TWS share witnesses, comparable same-clock history, complete comparative exit paths, multi-day recordings and a natural protected SIM entry through flat. No PAPER or LIVE readiness implied.
