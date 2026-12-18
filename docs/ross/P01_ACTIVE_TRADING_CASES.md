# Ross P01 active trading cases

These are offline regression scenarios derived from the [supplied trading recap](https://www.youtube.com/watch?v=j9qxdyQHJgs). The recap describes Webull. It establishes no IBKR order limit or fill guarantee. Quantities below are synthetic fixture inputs.

## Cases under test

- **TKLF, 2:00–3:17.** A 2,519-share buy is rejected. Disarm the symbol, retain the reservation until execution history and a verified flat snapshot agree, then release it without a realized trade. Do not split the request or infer another symbol's limit. A new attempt requires fresh eligibility, price, sizing and authorization.
- **JUNS, 4:04–5:01.** A 2,400-share limit buy at $2.70 receives 1,000 shares at $2.62. Retain the other 1,400 as pending until confirmed cancellation. Confirm protection on the actual inventory. In the fixture, selling 1,000 at $3.14 yields $520 before costs. Replayed executions must have no effect. A conflicting late execution freezes the record for reconciliation.
- **OMSW, 5:15–5:41.** A leader can attract attention with missing news or excess float. Manual monitoring and registry recognition remain separate from risk approval. Do not infer a verified catalyst from a scanner alert.

## Remaining broker lifecycle tests

| Event | Required evidence and response |
|---|---|
| Submit acknowledgement lost | Reconcile order identity, open orders, executions and positions before retry. Keep cash reserved while ambiguous. |
| Partial buy followed by another fill during cancel | Recompute net shares after every execution, reconcile stop coverage and cancel only the remaining quantity. |
| Exit rejected or partially filled | Keep ownership of the remainder. Reconcile outstanding exits and protective orders before any replacement. |
| Stop fills during manual exit or modification | Account for both execution streams and prevent a sell beyond remaining bot-owned shares. |
| Halt, stale feed or disconnection while exposed | Block additions, surface protection gaps and verify working orders on reconnect. A missing callback is not a cancellation. |
| Restart with multiple workers | Join by account, contract, strategy, order and execution identity. Quarantine external holdings, unresolved corrections and duplicate callbacks. |
| Execution bust or delayed fee after flat | Reopen reconciliation and recompute cash, realized P&L and the daily lock before allowing re-entry. |
| Multiple simultaneous alerts | Preserve ranking order, share one account budget and reject duplicate exposure on the same contract. |

## Simulation integration

Pass an already connected native read-only data client as `native_client` to `CoreOrchestrator.configure_ross_sim`. The host still owns subscriptions and supplies ranked or pinned scanner rows with verified volume evidence, request ID and an aware decision time. Advance while the request is active. The session checks the original client and connection epoch and reads the native first complete snapshot. Leave replay quotes and archived receipts empty in this mode. No connection, order submission or new subscription starts here.

For a watched contract set `RossSimFrame.family_terms[stock]` to `None` for recognition or a tuple of family, expiry epoch, limit cents and shares. The history provider must handle 1m, 10s and 5m requests. Inspect `session.observations` for the registry results. First Pullback, Bull Flag and Consolidation Breakout have explicit completed-bar SIM routes. They require a close above the trigger, rising volume over the preceding bar, intact stop, current ask, arming and risk approval. These are conservative SIM assumptions for evaluation. Micro Pullback retains its separate preparation and confirmation. Other families require their own trigger authority. A detected risk-off signal blocks new entries in the monitored frame.
