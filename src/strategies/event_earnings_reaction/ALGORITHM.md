# P11 · Event Earnings Reaction

P11 trades the price response to an identifiable issuer earnings release. Earnings can beat consensus while the stock falls, particularly when guidance falls short. The system needs both an observable release and an entry that fits what the price actually did.

## Five setup families

| Family | What qualifies | When the idea fails |
|---|---|---|
| SF_EARNINGS_REACTION | The first directional reaction confirms a measured earnings surprise. | The event, comparator or observed reaction cannot be established. |
| SF_EVENT_CONTINUATION | The move resumes after digestion of the release, a pullback or later confirmation. | Price loses the continuation structure or evidence expires. |
| SF_EVENT_REVERSAL | An initial move fails and price confirms a move against the original surprise. | Price recovers the failed extreme. |
| SF_OPENING_RANGE_BREAKOUT | Trading breaks an already observed opening range, directly or after a retest. | The break fails back into the range. |
| SF_RANGE_EXPANSION | Price breaks out of a measured range after the report. | Price loses the expansion level. |

## Choices inside the families

* **Earnings and guidance.** Compare like fiscal periods, units and accounting bases. Signals cover consensus EPS, narrowing or widening losses, transitions across breakeven, revenue, EPS and revenue agreement, surprise relative to analyst dispersion, operating margin, cash flow confirmation, GAAP and adjusted agreement, guidance against consensus, guidance against prior guidance, beat-and-raise or miss-and-cut, and conflicting earnings and guidance.
* **Conference call.** Compare the prepared remarks with prior calls, measure incremental information in management answers, or detect management answers that reverse the tone of the presentation. Only use information already public at decision time.
* **Session structure.** Gap drive, opening-range break, opening-range break and retest, first pullback, post-gap base, VWAP reclaim or loss, VWAP hold or rejection, range expansion, failed gap and opening trap. Two additional structures compare the underlying equity with a pre-release options-implied move: continuation beyond that distance or failure after exceeding it. An intraday release break and a verified halt-reopening break use their own event clocks. A reopening quotation alone cannot establish resumed trading.
* **Delayed drift.** Candidate measures include analyst EPS surprise, seasonal standardized unexpected earnings, joint EPS and revenue surprise, abnormal announcement return, breadth of subsequent analyst estimate revisions and muted reaction followed by confirmation. Friday and crowded-announcement-day conditions identify attention-related hypotheses. A calendar condition alone cannot open a trade.

## From candidate to exit

1. Bind symbol, fiscal period, publication time and source to the event. Use estimates and option quotes observed before publication. Keep the date a correction became known.
2. Select a setup and direction from the information observable at decision time. Require its market data and an actual price trigger. Several observations can describe a single trade.
3. Record the entry, structural invalidation and available size. In execution replay, apply cash, borrow, exposure and loss constraints and account for costs.
4. Track filled shares and remaining quantity through partial exits. Preserve the position across a restart. Identify the exit reason and associate subsequent settlement with the simulated fill.
5. Evaluate distinct issuers and market periods out of sample. Split data by time, retain delisted names, model spreads and costs, and report net performance by family and direction. Synthetic detector tests establish behavior; a historical profitability claim requires historical data.

## Research basis

* [Jegadeesh and Livnat, Revenue Surprises and Stock Returns](https://pages.stern.nyu.edu/~jlivnat/drift%20revenue%20and%20earnings.pdf)
* [Matsumoto, Pronk and Roelofsen, earnings call presentations and discussion](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=943928)
* [Attention to Market Information and Underreaction to Earnings on Market Moving Days](https://www.cambridge.org/core/journals/journal-of-financial-and-quantitative-analysis/article/abs/attention-to-market-information-and-underreaction-to-earnings-on-market-moving-days/10D872F0E8756FF1C84971CA0C9B9B2F)

See [REPLAY_GUIDE.md](REPLAY_GUIDE.md) for the execution contract and remaining evidence gaps.
