# LEAN Python migration — M2535 (offline checkpoint)

Pinned LEAN source: QuantConnect/Lean commit `b8e3449b351389bdec58cd12b4c8995c02cef98e` (Apache-2.0; license preserved in the source archive). This snapshot is a **research and migration branch**, not a production trading release. It contains adapted Python methods and host source, reproducible synthetic/native-reference fixture comparisons, generated method indexes and the migration ledger. It does not contain the private MDC captures, private trading research, account data, or the private recovery archive.

## Verified scope
- 43,607 indexed definitions in 4,305 pinned native source files.
- 26,127 runtime identities; 23,622 ordinary scoped comparisons (90.41%), 761 separately verified intentional exception contracts (93.32% combined); 1,131 source-empty dispositions.
- 613 original runtime identities outstanding, including 57 independently tested but not production-integrated replacements. Of these, 23 are trading-core, 31 runtime orchestration, 559 remaining tooling/contracts.
- All 43 saved M2535 comparison reports, the exact append-only ledger and the explicit offline staged resolver reproduced in a clean copy of this **public-only source bundle**.
- No claim of full production or numerical equivalence. No broker connection, strategy activation, live or paper order submission. The private Engine 3/winner tests remain outside this public package.

## Restore and rerun
The archive is split into binary parts to preserve exact bytes with independently checked Git blob IDs and SHA-256 digests. From this directory:

```bash
python restore_source.py --out restored_m2535
cd restored_m2535
python -B verify_m2535_public.py
```

The restore checks every archive member and the full archive SHA-256, rejects traversal/duplicates and refuses to overwrite an existing destination. Native fixture regeneration requires the individual group prerequisites and pinned upstream source; the public verifier replays saved independent native golden outputs. The reviewed staged sources are mirrored under `review/` for convenience; the archive is authoritative. No automatic execution or modification to existing IBKR system files.
