# Ross P01 local integration, 22 December 2026

Target main d9f655225d112c5cf6e961aa941c1c1415383e80. This is a selective integration against a partial checkout. Do not merge the original stacks as a unit. This comparison covers the pre-publication source state.

| Source | Resolution |
|---|---|
| #1617 | Reuse the primary listing for SMART issuer queries and include it in the refresh key. Port offline watch chart, typed 1m and 10s observations, measured VWAP, cost scenarios and breakout review. Keep acquisition in the existing collector. No second broker client or additional runtime history owner. |
| #1618 | Retain current contract-specific batch invalidation, filename and digest checks, typed PAPER entry terms and recovery. Do not transplant legacy overrides for the SDK or performance accounting. |
| #1621 | Keep current scanner receipt selection and provider-specific lookback. Carry across separate closed-session display metrics, non-finite input handling, watch-only trigger review and summary. Reject closed-session Ross Focus. Keep current contract-aware ledger and no automatic promotion. |
| #1633 | Keep current exact gain and volume evidence checks. Do not replace with the older scanner-only research fixture. |
| #1643 | Keep current market timestamp phase validation and receipt-time freshness. The older matched-clock hunk would discard checks. |
| #1645 | Keep current positive non-synthetic candidate identity and supplied SIM clock. Shared fixture already uses the New York trading date. Added tests on both sides of New York midnight and fractional ADV20. |
| #1656 and #1657 | Previously verified as ancestors of main. No reapplication. |

Changes are research and preparation only. Watch charts need supplied, completed observations. No new IBKR WAP capture, subscription path, order release, or broker tests. Existing PAPER guards were inspected, not independently certified. Shared utilities still require repository-wide regression testing before publication. Additional six-priority validation requirements remain in P01_LOCAL_SIX.md. The local tests use fixtures and no market connection.

The accompanying patch contains the six-priority changes and this reconciliation. The local test log is for the selected offline suite. Check base revision and file contents again before any PR. No private recordings are included.
