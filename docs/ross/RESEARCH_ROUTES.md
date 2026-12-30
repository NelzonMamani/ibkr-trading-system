# Comparing Ross and scanner Top 5 in supervised PAPER

The operator environment variable ROSS_PAPER_TOP5_MODE defaults to OFF. COMPARE considers the current first five scanner ranks alongside Ross on eligible cycles. FALLBACK considers them only when automatic focus is empty. It does not replace a rejected trade or refill ranks 6 onward. An explicit manual selection remains separate. A symbol shared by multiple routes is evaluated once and reported in a combined group.

Ranking is only a nomination. Existing signal, session, quote, risk, ownership and release checks still apply. The supervised release remains MICRO, one share, one attempt, standalone ABCD. Never restart or rearm based on a missing signal, disconnect or operator stop. Limited streams may leave candidates uncovered. Review these gaps before comparing outcomes. No collector changes are required.

## Offline comparison

Use a fresh private output folder and closed supervised journals. For example, from the repository root run

    python -m tools.ross.route_report --output private/study01 ross-paper-a.jsonl ross-paper-b.jsonl

Keep these files private and outside version control. Duplicate run IDs are rejected. Retain labelled copies separately.

- focus.csv records cycle observations, rank, exclusions, Engine 2 inputs and stream binding. Repeated cycles are not independent opportunities.
- pattern_reviews.csv contains detections available in cycle traces. Review the chart up to detection time before inspecting outcomes. Mark VALID, FALSE or UNCLEAR with reasons. Missing traces do not prove absence. Finding missed setups requires independent review of unflagged windows too.
- signals.csv tracks signal cases, including incomplete evidence. Join trials using run and case.
- shadow_trials.csv preserves policy results and incomplete observations.
- shadow_scores.csv compares eligible cases with all 18 policies observed at the same horizon. Compare policies within route, family, timeframe and horizon. Report coverage alongside scores. A positive gross result may lose after costs. Never sum horizons or policies as independent trades.
- paper_receipts.csv separates broker evidence from simulated exits. Check stop acknowledgement and terminal inventory. Unknown receipts cannot establish completion.

AUTOMATIC means Ross alone, TOP5 means scanner emulation alone and MANUAL means actual operator input alone. Keep overlap groups separate. Compare similar session windows and validate promising policies on later unseen days. A losing trade can still have a valid setup.
