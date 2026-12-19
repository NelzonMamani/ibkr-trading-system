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

For a watched contract set `RossSimFrame.family_terms[stock]` to `None` for recognition or a tuple of family, expiry epoch, limit cents and shares. The history provider must handle 1m, 10s and 5m requests. Inspect `session.observations` for the registry results. First Pullback, Bull Flag and Consolidation Breakout have explicit completed-bar SIM routes. They require a close above the trigger, rising volume over the preceding bar, intact stop, current ask, arming and risk approval. These are conservative SIM assumptions for evaluation. Micro Pullback retains its separate preparation and confirmation. Additional routes use the trigger checks described below. A detected risk-off signal blocks new entries in the monitored frame.

## Additional setup routes

The SIM host may supply a dictionary of family names to (expiry, limit cents, shares) per contract in preference order. Once one setup goes to risk, the same observation cannot try another family to evade a rejection. A pending Micro Pullback has priority.

The history callback can append a LevelSet and an optional structure context dictionary to the existing contract, session, observation time and candle mapping. Use same-contract measurements available at that observation. Supply verified prior close, completed premarket reference and opening range when needed. The SIM session derives spread and RVOL context from the current scanner evidence.

- ORB, Key Level Break, ABCD, Cup Handle, Momentum Reclaim, Premarket High Break, Opening Drive, Flat Top Breakout, Ascending Triangle, Pennant, Range Break, HOD Break, EMA Pullback, VWAP Pullback, Three Bar Pullback, Stair Step and Second Pullback use their existing trigger evaluators and the policy's execution timeframe. Require FIRED, a completed close above the level, higher volume than the preceding execution candle, an intact stop and exact cent prices.
- Gap and Go and its Gap Continuation alias share the offline PMH measurement. Require the fixed completed PRE reference through the New York open, contiguous 10s history from the previous bar, a first confirmed cross and an on-grid stop. The detector's generic level alone cannot authorize entry.
- Halt Resume lacks authoritative tape. Gap Fill and Parabolic Exhaustion are context or risk signals. Opening Fakeout and Failed ORB Fakeout are short signals. None authorizes a long SIM entry.
- The SIM matrix covers 22 canonical long entries and two aliases from synthetic candles through risk approval and refusal. Selection facts and account configuration are controlled. Separate trigger tests isolate each execution owner. They do not establish natural market frequency, profitability or full live execution.

## Staged SIM exits

For an owned trade use request_exit or the frame's exit_requests, keyed by the original trade key. Native-backed SIM sessions require staged exits. The legacy isolated replay helper still models atomic exits. Send protective executions through stop_fill, including during cancellation. Report other executions through fill.

Feed one verified ExitReceipt per trade per frame through exit_receipts. Include the attempt, monotonically increasing reconciliation revision, matching execution ledger and position snapshot, all working sell quantities and replacement state. A CLEAR receipt may release only the net quantity left after pending buys and competing sells are gone. Inspect session.exit_quantities and the SIM cycle trace. These quantities are never transmitted.

After REJECTED or CANCELLED, a later CLEAR revision and explicit membership in retry_keys are both required for the single permitted retry. A second rejection stays frozen for review. A disconnect, timeout, old revision, changed reason, ambiguous fill or missing acknowledgement never authorizes a replacement. Broker-side order identity, automatic crash recovery and real stop replacement remain separate validation work.

## Pending exits across a planned SIM restart

After a decision frame, call `session.account.save_and_disconnect(path)`. Keep its returned digest separately. Use the same cash configuration on a fresh dedicated SIM orchestrator and pass `recovery=dict(path=path, digest=digest, snapshots=snapshots)` to `configure_ross_sim`. The host must supply the latest checkpoint and independent evidence for every outstanding trade. This is an explicit handoff. There is no continuous journal or broker lookup.

- For ordinary positions supply the matching protected Snapshot. For a staged exit supply ExitRecovery(receipt, observed_at, executions) keyed by the original plan key. The receipt contains the complete ledger. The extra mapping contains only newly witnessed execution IDs, each mapped to a pair of order role (ENTRY, STOP or EXIT) and aware execution time.
- Require a newer observation and reconciliation revision, matching attempt, exact prior fills, reconciled quantities and no ambiguous stop replacement. A working sell cannot be resubmitted on restart. A confirmed rejection still consumes its attempt. The original single-retry ceiling survives subsequent restarts.
- A restored pending-exit session processes exit receipts only. Arming is cleared. No quantity is issued during restore. New entries remain disabled even after flat because the complete risk service state is external to the checkpoint. Inspect missing or conflicting evidence independently.

See [interview lessons](P01_HYPER_SCALPING_LESSONS.md) for proposed discipline metrics and a multi-signal replay.
