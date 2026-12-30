# M2536 P2 — bind all 20 preverified staged configuration methods

An explicit offline-only configuration facade exposes all twenty existing
M2535 staged method identities via a dispatch table, and PascalCase API
adapters used directly by original generated LEAN consumers. The underlying
M2535 configuration port is retained, not silently patched. This binding
replays all 81 saved exact native Newtonsoft config observations, including
nested overrides, scalar conversion, defaults/reset, CLI union/merge, output,
and flatten. The two internal token overloads are tested against the publicly
observed native values. This is not new original-body method credit.

The adapter owns an isolated caller-supplied local root. It rejects absolute,
parent-traversal and escaping symlink paths, including writes and CLI config
selection. It serializes calls with an RLock, returns snapshots of Settings
rather than writable aliases, and permits no launching, networking, brokerage,
or order execution. Synthetic tests bind nine original generated configuration
readers directly, verify two independent host states and persisted reloads, and
verify 256 distinct writes through eight worker threads. These are synthetic
host integration checks, not additional native equivalence evidence. Do not
treat the path checks as a defense against hostile concurrent filesystem races;
the caller must supply a dedicated local sandbox. Not production integrated.

Public import: `from RossLab.tool2536_config.host import OfflineConfig`.
Construct with `OfflineConfig(root, filename="config.json", offline=True)`,
then `host.GetInt(key, default)`, `host.GetValue[int](key, default)`,
`host.TryGetValue[int](key, default)`, or `host.call(exact_method_id, ...)`.
The generated consumer context binds `ctx.Config = host`.

Reproduce from this directory:

```bash
python -B compare.py | cmp - integration_checks.json
python -B test_host.py | cmp - host_checks.json
```
