# M2536 P2 — passive dynamic command host, callback parsing, statistics names

Reuses exact pinned M2535 native command/DTO comparison corpora (source archives and hashes are validated). No generated module is modified. Eight original generated command methods now execute inside a bounded passive Python host and agree with 41 previously native-only command/reflection observations. Three separately staged repairs address unsupported dictionary comparer construction/storage, missing literal-string ToString conversion in callback construction, and missing dictionary OrderBy in statistics names. All 58 total reference observation rows reconcile; 4,800 grouped synthetic host checks verify repeatable casing, value overwrite, typed objects, registered reflection, actual JSON parsing, malformed inputs, explicit unsupported key handling and no execution. Synthetic checks are not credited as additional native observations.

The host is explicit `offline=True` only. It supports printable ASCII storage keys while preserving first spelling and case-insensitive updates, not general CLR invariant culture equality. Reflection is limited to deliberately registered public members, and native JSON behavior is represented by the same controlled serializer/parser dependencies from the original fixture. The default host additionally parses actual Python JSON, but no claim of full Newtonsoft, CLR dynamic binder or Unicode equivalence is made. Command.Run is blocked in the host; there is no network, broker or production integration.

Rerun from this directory:

```bash
python -B compare.py | cmp - checks.json
python -B compare.py --staged | cmp - staged_checks.json
python -B test_host.py | cmp - host_checks.json
```

Prior exact native source runs, where Mono is installed, live in `../tool2535a_commands` and `../tool2535a_dto`.
