# LEAN M2536 — explicit offline migration hosts

Continuation of M2535 in this same draft migration branch. This update adds **59 migration artifacts** and leaves the M2535 archive and existing production code unchanged.

- All 57 previously staged identities connected to scoped offline hosts (22 core, 9 orchestration, 6 API/contract, 20 configuration). Cross-lane 809 assertions passed with sockets and child processes blocked. This is not production integration or full native numeric parity.
- 9 additional original methods pass retained independent native reference comparisons, including one explicit staged dependency.
- 3 new native-compared staged candidates; 30 source-contract tested identities and one dependent source-contract check await independent native differential confirmation.
- Remaining original-method ledger: 604 (23 P0, 31 P1, 550 P2), including 57 prior staged offline host bindings and 3 additional native staged candidates. Ordinary scoped coverage 23,631/26,127 = 90.45%, combined with exception contracts 93.36%.
- 13 M2536 receipts, cross-lane composition, and append-only migration ledger reproduced. Native reference observations are previously generated pinned native goldens; no new native C# execution claimed in M2536. Full LEAN production and numerical equivalence remains incomplete.

## Verify
First follow M2535/README.md to restore the exact public migration base. From M2536:

```bash
python restore_update.py --root ../M2535/restored_m2535
cd ../M2535/restored_m2535
python -B verify2536.py
```

The restore validates every part, archive and member digest, and rejects overwrites or paths outside the exact restored base. Reviewable source and receipts are mirrored under `review/`. The public P0 verifier omits only the private frozen-Engine-3 file hash check; private replay remains separate. No raw MDC data, private winner controls, broker connection, or production activation.
