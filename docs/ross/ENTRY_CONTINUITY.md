# Internal quote continuity experiment • 24 December 2026

Base e209a53f. Checks on the published branch are separate. Research only.

Across 117 unique windows the original replay reports were unchanged when new fields were removed. All three shadow policies used the same 26 triggers and underlying bound books, the original ten-second deadline and the first qualifying snapshot. Stop on a subscription change. Reject an ask below trigger or a bid at or below stop. Neither bid arrival nor outcome after entry participates in admission.

|Timing rule|No book|Invalidated|First valid bid before expiry|Expired|
|---|---:|---:|---:|---:|
|Current clock|5|1|5|15|
|Both sides and any paired market clock at most 1s old|13|0|7|6|
|Both sides and any paired market clock after decision|5|2|6|13|

The one-second rule retained the five original handoffs and added HTCR second pullback and EHGO ABCD. It left seven fewer eligible entries and increased risk on two matched entries. The after-decision rule added two but lost one. An uninterrupted initial handoff does not prove protection over the holding period. Do not activate either rule from this sample.

Journal tests cover focus retirement, invalidation, global interruption and nonterminal startup warnings. Paired evidence expires from the market clock. No orders, broker API calls or permissions are added. Source files for this follow-up are kept separately from the PR.
