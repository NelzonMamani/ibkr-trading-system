# P16 Cross-Sectional Relative Strength Rotation

At the first regular-session open of a new month, compare the same eligible securities using only prior completed observations. Rank the instruments, qualify the selected rule, and rotate a cash-funded book. Strength is relative to the chosen universe. A leader in a falling market can still lose money.

## Four governed setups

| Family | Rule used in replay | Effect |
|---|---|---|
| Relative strength leader | Rank a complete point-in-time cross-section. The original 20-return mean/volatility leader additionally requires a fresh intraday EMA pullback and reclaim. | Legacy replay emits one long SIM intent. The monthly portfolio path selects a leader sleeve. |
| Relative weakness leader | Rank the weakest names or select deteriorating former leaders. | Reduce only shares already held in the named weak sleeve. |
| Cross-sectional relative strength rotation | At a scheduled rebalance compare holdings with the eligible ranked targets. A configured exit-rank buffer can retain incumbents. | Sell excluded names and trim excess holdings before purchasing eligible new leaders. |
| Macro regime shift | Compare prior and current gate states on the same panel. A 200-session market or breadth regime must cross, or the set passing the absolute cash hurdle must change. | A confirmed risk-off shift can target cash. A missing receipt produces no decision. |

## Research inventory

| Layer | Selectable methods or conditions |
|---|---|
| Formation return | 21, 63, 126 and 252 sessions; 6-minus-1 and 12-minus-1 skip the latest 21 returns; equal-weight standardized six/twelve horizon composite. |
| Risk adjustment | Legacy 20-return mean/volatility, volatility-adjusted six/twelve composite, 63-session excess Sharpe with observed cash-reference returns. |
| Price and participation | 52-week high proximity using adjusted daily highs, positive continuous winner (frog-in-pan), positive price acceleration, volume-confirmed strength, fresh relative-line breakout and relative-line moving-average reclaim. |
| Common-market effects | One-factor market residual strength with separate model fitting and scoring windows. |
| Leadership history | New leader, persistent leader, rank improvement, rank deterioration and leader exit on comparable frozen point-in-time cohorts. |
| Industry and sector allocation | Rank sector or industry constituents, select leaders within sectors, allocate neutral sector sleeves, select hierarchically by sector then industry then names, or rotate individually classified sector/industry ETF proxies. |
| Defensive overlays | Market above 200-session average, candidate return above cash on a 12-minus-1 window, breadth above 50%, explicit upward or downward breadth crossing. |
| Ownership and costs | Long-only whole shares, explicit target weights or buffered ranks, bid/ask and displayed size, turnover cap, commissions, cash limits, recorded settlement timestamps, residual targets and durable cycle idempotency. |

The score implementations define trading-session approximations. The residual score uses a single market factor. The industry score aggregates security scores by classification. These choices do not replicate a proprietary index or establish its historical returns.

## Inputs and sequence

1. Supply a point-in-time membership list, distinct contract-bound daily adjusted history for every member, and a covered exchange calendar. Every instrument must end on the same prior session and share all formation dates. Benchmark, cash and classification receipts are required by the relevant methods.
2. Submit a RotationRequest to the strategy in SIM. Inspect last_rotation_selection, or call measure_rotation directly. The process_watchlist path returns no broker intents for the portfolio route. The separate EMA leader path retains its existing shared SIM order and exit lifecycle.
3. Apply the selection to execute_rotation or RotationStore.execute_selection with fresh two-sided quotes for affected contracts. The portfolio model quotes sales at bid and purchases at ask, with whole-share sizing and modeled depth. RotationStore commits holdings, cash, pending proceeds, fills and remaining quantities atomically.
4. Evaluate successive observation periods without revising earlier returns or cash. Absent selection, keep the prior book. A confirmed risk-off selection may liquidate within volume and turnover constraints.

Run the included synthetic chronology demo from the repository root with `python -m tools.p16_rotation_replay --demo`. Its sample exercises a classic score and two rebalances. For all methods, use the receipt-bound research adapter and family-specific tests.

## Evidence and limits

The ranking and portfolio inputs here are supplied synthetic observations. Automated point-in-time universe acquisition, delisting return coverage, actual borrow/short execution, broker order acknowledgments, partial-fill reconciliation, and historical out-of-sample results are outside this evidence. Displayed quote size models hypothetical immediate fills. Actual live group holdings and real settlement require independent broker receipts.

## Research references

- [Ken French data library — monthly momentum factor](https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/Data_Library/det_mom_factor.html)
- [George and Hwang — the 52-week high and momentum investing](https://doi.org/10.1111/j.1540-6261.2004.00695.x)
- [Moskowitz and Grinblatt — industry momentum](https://doi.org/10.1111/0022-1082.00146)
- [Blitz, Huij and Martens — residual momentum](https://doi.org/10.1016/j.jempfin.2011.01.003)
