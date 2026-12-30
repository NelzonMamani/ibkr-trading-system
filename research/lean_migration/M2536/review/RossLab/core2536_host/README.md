# M2536 offline P0 core integration

This module consumes all 22 hash-verified M2535 P0 repaired bodies through the
existing resolver, with typed Python runtime adapters. It does not overwrite
any original generated method, test fixture, frozen strategy, or previous
checkpoint.

Run from the recovered checkpoint root:

```sh
python -B RossLab/core2536_host/verify.py | cmp - RossLab/core2536_host/host_checks.json
python -B RossLab/core2536_host/native_receipt.py | cmp - RossLab/core2536_host/native_checks.json
```

The first check is independent of previous fixture contexts: actual Python
port order, fee-model, enum, option-position, strategy-matching and pricing
classes feed the host. It verifies 1,553 assertions with socket and process
creation blocked. It checks all 22 method IDs and the exact Engine 3 source
digest. The second check replays 86,155 *previously compiled native* golden
rows through the hash-checked M2536 resolver, zero mismatches. Native contexts
remain controlled and are intentionally not called actual market/broker
integration; native reference sources and fixture hashes are preserved in
the earlier groups.

## Host scope

- Six brokerage model order predicates: pure offline validation of typed
  security/quote/order records, explicit order types and two TIFs, no
  contingent orders. Receipt `execution_allowed=False` even when the modeled
  rule check passes. Invalid or absent dependencies fail; diagnostic tokens
  are not exact native message text.
- Brokerage-name recognition: typed existing Python fee/diagnostic models,
  direct and wrapped, not actual brokers.
- Index exchange/market tables: exact complete native table keys, ASCII
  case-insensitive lookup, explicit missing result.
- Pricing provider and seven binomial factories: exact typed constructor
  route and generic specialization identity. Two supported routes return
  the existing Python price-model approximations (BS and CRR); the other six
  expose named construction routes and explicitly reject evaluation. Neither
  approximation is certified for full QLNet numerical parity.
- Option predicates, reference resolution and score: exact scope against
  typed existing port option-position and match objects.
- MatchOnce: actual existing port leg matching and quantity conservation
  with either built-in objective. No custom callbacks, margin models or
  unverified external dependencies. The prior native local-function repair
  is routed, but full native option matching/ordering and margin equivalence
  remain incomplete.
- Upstream AbsoluteRisk enumeration: empty returns empty; nonempty raises
  before exposing partial results. The pinned upstream implementation ends
  with NotImplementedException; no fabricated risk ordering and no parity
  credit.

These results justify **22 scoped offline integrations**, not 22 newly
verified original generated bodies, not live/PAPER readiness, and not full
production-host integration. Original-method ledger credit remains zero.
