# Cost-aware price expansion evidence

These standalone broker-free helpers are for isolated offline research and
shadow diagnostics. No scanner, order routing, cash allocation, active risk
policy, or protective-stop behavior is changed.

- `runway.py`: computes a minimum raw bid needed to cover modeled entry
  price, both fees and modeled adverse exit slippage, using integer prices
  and money. Explicitly distinguish a conservative hypothetical reserve
  price from a strictly enforced all-in entry cap. Fee and slippage models
  must be provided by the caller; this is not a quotation of broker fees.
  A prior observed high is a historical reference, not a guaranteed target.
- `ordered_impulse.py`: identifies ordered multi-minute impulse and
  retracement structure from completed receipt-known trade bars. Explicit
  discontinuities reset history; zero-volume slots do not create extremes.
  No assumption about high/low ordering within one candle.
- `ignition.py`: extracts internally consistent reported trade-size and
  cumulative-volume changes, observed quote lift and earlier quote-touch
  evidence. Does not infer aggressor direction, volume completeness, or fill
  execution. Same-timestamp ambiguity and source discontinuities are explicit.

Research replay identified cost hurdles, sparse executable positive
opportunities and unresolved exits. No researched filter or sizing change
has established profitable independent out-of-sample trading, and none is
approved as an execution rule. Archive controls and current original
strategy remain unchanged. Raw market data and private replay ledgers are
not included.

Run isolated synthetic tests from repository root:

    python -m unittest discover -s research/ross_selection/price_expansion -t . -p 'test_*.py'

Run broader repository CI separately before integration.

- `premarket_rail.py`: receipt-clock tracker for an explicitly bounded
  premarket session. It distinguishes full coverage, partial observed
  levels, no traded prices and conflicting bars. Late historical callbacks
  cannot backdate availability. Idle observations supply time coverage but
  not price extremes. It is a collector/observation building block, not
  an integrated broker request scheduler or execution signal.
