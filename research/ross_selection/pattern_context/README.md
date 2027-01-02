# Causal pattern context and release research

These standalone, broker-free helpers support shadow observation and offline
research. They do not change scanner selection, strategy routing, capital
allocation, orders, stop management, or existing strategy behavior.

- `causal_context.py`: completed, receipt-known 5-second trade evidence with
  explicit discontinuity handling; range, returns, volume ratios, and
  typical-price VWAP/signed-volume *proxies*, not exact session VWAP or tagged
  aggressor volume. Missing evidence remains missing.
- `watch_release.py`: a setup opens a bounded watch rather than an immediate
  order. Later quote receipts may confirm a prior bid rail with an observed
  dwell, one-cent spread, depth and maximum chase constraint. Ambiguous
  receipt ties, invalid books and scope changes cannot confirm a release.
  The caller must verify selection, phase, current book and risk again.
- `permutation.py`: fixed-grid training-only screening of causal features,
  with a separate chronological holdout. Nonfills, priced exits and unresolved
  positions are distinct. The diagnostic unresolved-position penalty is not
  realized P&L. Outcomes are never consulted for a live filter decision.

The research does not establish a profitable entry rule. No thresholds are
promoted to execution and no archived market observations are committed.
Independent opportunity labels can overlap; sequential account replays require
a separate cash, position and order lifecycle. Receipt clocks and conservative
source-clock bounds must be reported separately. Never infer a fill from a
candle or a locked book.

Run the isolated tests from repository root:

    python -m unittest discover -s research/ross_selection/pattern_context -t . -p 'test_*.py'

Run broader repository CI separately. Source archives, quote tape and
private replay ledgers are intentionally excluded.

- `locked_quotes.py`: isolated bounded quarantine classifier for extremely
  brief locked-book episodes. It does not infer execution, consume a pending
  order clock, or modify an existing protective stop. The caller must wait
  for a valid observed recovery and continue ordinary execution validation.
  Improved exit coverage in replay did not establish positive expectancy,
  so this is a diagnostic alternative, not an enabled management change.
