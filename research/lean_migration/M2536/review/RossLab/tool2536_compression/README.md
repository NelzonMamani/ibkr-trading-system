# M2536 P2 — bounded compression implementation

Twenty outstanding Compression.cs identities now have a working, isolated
Python implementation of their valid-input source contracts. Pinned C# source
file and Git blob hashes are validated against the M2535 exact native source
inventory. This turn does **not** rerun the native C# library: the host is
source-contract verified only. It may not be assigned original/native parity
credit. All 2,167 counted operations/tests use actual ZIP files/streams and
independent Python zipfile content/order/CRC checks or source-prescribed return
and ownership assertions.

Implements string/byte/line archive creation, append without rewrite when an
entry exists, deliberate overwrite, single/multi memory ZIP, stream/file ZIP
update, text decoding, entry names, line iteration and CRC checks. No shell or
broker interaction. Scope is bounded, trusted, regular-file ZIP inputs with
seekable streams; callable append writers are trusted caller code. Explicit
containment and entry validation reject unsafe names, traversal and escaping
symlinks. There is no extraction-to-filesystem feature or arbitrary native
library loading. Zip64/metadata/compressed byte parity, corrupt-prefix recovery,
encrypted/multivolume ZIP, OS encoding/open-flush parity, CLR exception/log
identity, async scheduling and host resource behavior outside the tested scope
are not certified. Successful file updates are atomic and failures generally
leave prior files intact rather than copying exact native partial-write
behavior. Read paths load bounded entry data eagerly and expose lazy iterators
where the API requests them; this is not actual native streaming performance.
The caller's sandbox must not contain hostile concurrent path swaps.

Public import: `from RossLab.tool2536_compression.host import CompressionHost, METHODS`.
Construct with `CompressionHost(existing_root, offline=True)`; invoke the exact
indexed method identity through `host.call(identity, *args, **kwargs)`.
Native async APIs have synchronous offline call completions; explicit modes
are `Create`/`Update`, compression-level names `NoCompression`, `Fastest`,
`Optimal`, and `SmallestSize`. Non-supported modes fail closed.

Reproduce from this directory:

```bash
python -B test_contract.py | cmp - source_contract_checks.json
```
