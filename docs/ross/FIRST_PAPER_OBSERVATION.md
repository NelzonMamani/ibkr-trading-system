# First supervised Ross P01 PAPER trade

## Keep the evidence separate

The v4 observer collects market data with the read-only client. After disconnect v4.3 distributes contracts across two isolated replay processes, each running detectors sequentially. The packaged replay uses the P01 registry, SetupMonitor, Selection and ActiveTrading with the quote-independent confirmation check, a minimal configuration with optional heuristics off, a trace object without network services, and one-share fixture sizing. No runtime RiskEngine, account, order submission or broker fill authority exists in that process.

| Experiment | Input | What a result establishes |
|---|---|---|
| E1 | Top gainers and point-in-time pillar evidence | Candidate selection diagnostics. Check p01_evidence.jsonl and shadow.jsonl. |
| E2_SYMBOL | Resolved symbol and closed chart history | Pattern results independent of pillars. No entry permission. |
| E2_HISTORICAL_ONLY | Late history cut back to a common chart time | Retrospective pattern study only. |
| E2_TRIGGER | Completed confirmation | Event with stable contract, family, timeframe and closing bar identity. A quote is optional. |
| E2_COVERAGE | Available pairs in the slot | Count of evaluated ten-second closes and failed attempts. |
| E3_DIRECT_SIM | First fresh cent quote on an observed test stock | Direct one-share simulation without a setup. |
| E1_E2_E3_SHADOW | Ranked stock, reviewed evidence and synchronized chart | Strict experimental filter and registry confirmation, independent of production focus. |
| SEQUENTIAL_SIM | Confirmed family with an eligible ask | Isolated simulated outcome per occurrence and family. |

One-share experiments reuse observations across families. Do not sum them as portfolio returns. A manual stop is set at approximately one percent below ask for this test. Sequential tests retain the pattern stop. An observed bid through the stop takes priority over the first observed bid after 120 seconds. No intervening fills are inferred. A remaining position is marked open. No commissions, slippage model or broker order acknowledgements. A short history, missing levels, inactive placeholders, zero-volume gaps and incomplete snapshots can prevent confirmation.

## Parallel development and sequential replay

The selection module consumes a frozen quote and its contract-specific evidence. It returns a diagnostic decision and individual pillar statuses. Only SELECTED can feed sequential recognition. Independent chart recognition uses the pinned stock without this dependency. A chart trigger survives a risk-off veto, while the sequential micro pullback test requires prior readiness, matching trigger and stop, no risk-off veto and an ask above the trigger.

The management module accepts a resolved stock and time-ordered usable quotes. A supplied plan selects the sequential path. Direct tests have no plan and cannot claim a trigger ID. Once admitted, a position can be managed using fresh prices even if later volume evidence is absent. A duplicate selection receipt cannot authorize admission.

The experimental software trail activates after the sampled bid gains the initial risk, measured from the entry ask to the original stop. It follows the highest bid one initial risk behind. It cannot move down. The original stop stays in place and a managed sell reconciles cancellation first. No broker modification occurs. Observed bids can gap through either level.

Use engine1_selection.csv for pillar decisions and engine3_management.csv for all independent and linked outcomes. Join sequential rows to the trigger CSV by event ID. Do not join a direct experiment to an unrelated signal on the same stock.

## Reading the trigger report

Open engine2_triggers.csv in each sample or the daily review. Each row names the setup, UK closing time, trigger, stop, source and linked simulated outcome. Prices are in cents. Use engine2_triggers.jsonl to inspect the individual source records and engine2_summary.json for coverage. Direct simulations never establish a trigger. No linked simulation means the sequential test did not produce an outcome for that occurrence.

The historical sweep examines available synchronized closed bars within each observation. It may recover an event that disappeared before the latest chart arrived. It never submits these events for sequential simulation. The micro pullback study requires prior readiness and a subsequent completed continuation with matching levels. Its chart events alone cannot authorize entries. Data gaps, delayed responses, missing levels, inactive families and unsampled time can prevent confirmation.

## Eight acceptance checks

1. Verify the integrated commit and relevant tests. Record the exact revision used.
2. Verify native market data, matching contract and session, share units and daily RVOL. Observer calibration belongs to the observer connection only.
3. Verify production selection with current float, news, restrictions and ranking. A corroborated public estimate and a headline screen still need production validation.
4. Observe a natural standalone ABCD trigger. Keep the chart, timing and trigger provenance. A fixture or manually pinned symbol cannot substitute for production selection.
5. Trace that intent through the actual PAPER risk and release checks. Retain any rejection reason. No replay output authorizes an order.
6. Before entry, verify PAPER identity, exclusive control, positions, orders, settled cash, current calendar and private broker-confirmed fee ceiling. Keep the receipt outside source control. Stop the observer before a separate supervised PAPER session.
7. Verify one-share submission, acknowledgement, actual fill and broker-confirmed protective coverage under supervision. Treat an uncertain result as unresolved.
8. Reconcile executions, fees, remaining orders, final position and P&L against the broker. Never act on external holdings.

For 21 December 2026 the repository's RTH_OPEN window runs from 14:30 until 15:30 UK, exclusive of the end. Check current exchange notices before a release. No calendar or account setting is applied by the observer.
