# P12_EVENT_NEWS_SHOCK_CONTINUATION — STRATEGY CAPABILITY MAP (No Partials)
**Timestamp:** 2026-02-08T01:28:21Z

## Canon coverage
- SF_*: classified ALLOWED/DENIED above
- XL_*: classified ALLOWED/DENIED above
- REQUIRED C_* enforced (baseline)
- REQUIRED K_* enforced (baseline)
- SCP_*/MCP_*: must be used as features/confirmations where relevant, never as direct triggers
- LVL/ZONES/INV: must be mapped per SF_* templates

## Required deliverables in code
- strategy_policy.py (all tunables + mapping tables)
- strategy module that implements E19 interface
- strategy-local tests
- E21 end-to-end verification evidence

## Research inventory and evidence requirements

The project catalogue names five families: NEWS_SPIKE, EVENT_CONTINUATION, HALT_RESUME, RANGE_EXPANSION and HIGH_OF_DAY_BREAK. The following ten research questions describe testable entry variants. Overlap is expected: one headline and breakout can satisfy several definitions. A trade must retain a single decision identity and the reason it was selected. PRIMARY_CONTINUATION, RECLAIM_OR_REVERSION and VOLATILITY_RESOLUTION are umbrella descriptions in strategy_policy_v2.py. PATTERN_FAILURE describes risk. Neither list counts additional independently verified trades.

| ID | Research question | Evidence to record |
|---|---|---|
| S01 | Does a weak first pullback after a strong news impulse resume? | First retracement, participation, pivot, resumption time |
| S02 | Does price clear the post-news consolidation? | Pre-break range, quote at decision, breakout time |
| S03 | Does a completed breakout survive a separate retest? | Frozen level, breakout time, subsequent retest low and confirmation |
| S04 | Does a flag following a directional pole resolve upward? | Pole, consolidation boundaries, contraction, flag breakout |
| S05 | Does price accelerate again after a slowdown? | Ordered impulse, slowdown and re-expansion measurements |
| S06 | Does a news-driven opening-range break continue? | Exchange open, fully completed opening range, subsequent break |
| S07 | Does the stock hold or reclaim volume-weighted average price? | Session anchor, VWAP known at the decision, hold or reclaim evidence |
| S08 | Does a lower-timeframe trigger agree with a completed higher-timeframe structure? | Aggregation boundaries, both completion times and directional evidence |
| S09 | Does a news-driven opening gap hold and extend? | Prior regular close, official session opening bar, gap hold and trigger |
| S10 | Does genuinely new information reinforce an earlier price shock? | Two distinct events, publication and observation times, issuer identity, duplication and revision checks |

### What the sources establish

- SAI Trades, *Trading the Open Playbook*, page 32, describes a strong first move on breaking news, a weak first pullback, and invalidation at its pivot. Page 22 describes the first retest more generally. These are practitioner examples. [Playbook](https://saitrades.com/wp-content/uploads/2021/03/Trading-the-Open-Playbook.pdf#page=32)
- Boudoukh et al. report different continuation behavior after extreme moves on identified-news days. Their study does not calibrate minute-bar entries. [NBER paper](https://www.nber.org/papers/w18725)
- Tetlock finds a weaker response to stale news. Reprints of one story should share its identity when testing secondary shocks. [Columbia Business School](https://business.columbia.edu/faculty/research/all-news-thats-fit-reprint-do-investors-react-stale-information)
- Zhou, Ma and Liu study the detection of corporate events in text. This supports evaluating event recognition separately from the price-pattern decision. [ACL paper](https://aclanthology.org/2021.findings-acl.186/)

### Additional source-derived candidates and scope

| Candidate | Distinct observable event | Relationship to P12 |
|---|---|---|
| Premarket-high break | After the regular open, break the high recorded from the earlier extended session. | Variant under news gap-and-go. A high of day computed only from regular-session bars has a different reference. |
| Red-to-green opening reclaim | After a news gap, trade below the regular-session open, then recover that opening price. | Variant under news gap-and-go. Record whether the reference is the session open or previous close. These represent distinct tests. |
| Event-anchored VWAP reclaim | Recover the average price weighted by volume since the catalyst became public. | Variant under VWAP continuation. A release partway through a bar needs trades with precise timestamps or exclusion of the mixed bar. |
| Second-day continuation from day-one support | An in-play name trends on day one, pulls into a previously established support area on day two, then resumes. | Research extension. Requires cross-session event ownership, overnight corporate-action handling and a distinct event-age policy. |
| Linked-company news read-through | A related issuer experiences a shock and the traded company responds with a lag. | Adjacent cross-instrument research; requires dated economic-link evidence and both instruments' prices. The P12 same-issuer gate intentionally excludes it. |
| Midday, afternoon or extended-hours breaking news | A genuinely fresh story arrives outside the current regular-session opening replay window. | Session-coverage gap across existing families. Test separately with session-specific spread, volume baseline, halt and cutoff rules. |

Warrior Trading lists a first opening-range break, premarket high, first pullback and red-to-green as entries within its Gap and Go approach. P12 additionally requires a fresh qualifying catalyst. [Warrior Trading course](https://media.warriortrading.com/2014/09/WarriorTrading-DayTradingCourse-Class12.pdf#page=10)

Brian Shannon describes using a significant event as a VWAP anchor. SMB Training documents a second-day pullback to support formed on the prior day. Each changes the reference data and trade chronology. [Shannon interview](https://technical.traders.com/free/V41C07645INTE.pdf) · [SMB second-day play](https://smbpowerpoints.s3.amazonaws.com/Second_Day_Play_Cheat_Sheet.pdf)

Cohen and Frazzini study a customer shock and subsequent supplier returns. Their horizon and evidence cannot establish an intraday peer-trading edge. [Economic Links and Predictable Returns](https://www.aqr.com/Insights/Research/Journal-Article/Economic-Links-and-Predictable-Returns)

### Historical acceptance

For each variant retain eligible events, rejected events with reasons, signal and quote timestamps, quantity, fees, slippage, realized return in initial-risk units, drawdown and event counts. Evaluate jointly with one portfolio budget and no double-counted fills. Split chronologically by event; related headlines and revisions must stay together. Preserve news as it was observable at decision time. Report results separately by catalyst class, session and liquidity. Synthetic replay validates rule behavior. Historical expectancy requires a point-in-time news and executable market-data sample, including non-winners.

END
