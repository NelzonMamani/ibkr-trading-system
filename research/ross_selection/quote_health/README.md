# Paired quote freshness and continuity diagnostics

A read-only evidence diagnostic, not an order-admission or execution component.
Keep a separate last received paired book, last usable paired book, source
timestamp, heartbeat and start of a currently supported quote chain. Report
silence, locks, crosses, unverified books, source-clock problems and recovery
without inferring new source timestamps from heartbeats, last trades or
cached side quotes. A fresh quote after an interruption cannot certify the
preceding missing path. No broker/order interfaces or production changes.

The caller supplies a scoped, observed paired book and validates its origin.
The default time bounds match the existing research convention (one second
receipt age, two seconds source age and inter-pair continuity); neither a
valid book nor any timestamp guarantees a real execution. A displayed bid
or ask is not an order acknowledgement.

Tests use synthetic observations only:
    python -m unittest test_quote_health.py

The full historical audit is retained privately; no MDC data or account
records are included in the repository.
