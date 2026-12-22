# P01 local research checkpoint, 22 December 2026

This cumulative patch includes the earlier reconciled batch. It is an offline development snapshot, with no collector replacement, deployment or trading approval.

## Reproduce

In a project environment run `python -m tools.ross.review_sessions --prior-sessions prior.json capture1.zip capture2.zip` with the original archives. Pass all days together. The prior calendar is supplied independently. Identical content is deduplicated and overlapping heartbeats are rejected. Summaries distinguish build, session and date. Source recordings stay outside this patch.

- Data. Compare 12 closed five-second bars in one chart subscription to a complete historical minute. Group by New York day, session, symbol, contract and UTC minute. Later receipts can corroborate earlier observations only retrospectively. Quarantine conflicting revisions. Same-provider agreement does not certify native volume units. Same-time RVOL needs 20 comparable prior dates.
- Selection. Count active peers when none of the top five have LIVE status. Reject incomplete ranks and suspect feeds. The alternative attention list measures coverage only. No selection threshold changes. On Windows run `python -m tools.ross.bridge_check "C:\absolute\project"` to check V7.3 bridge pins and virtual environment presence without starting providers. This cannot prove Windows dependencies, network or account availability.
- Recognition. Track first close back at or below the level, subsequent reclaim and stop touch in six ten-second intervals. Unobserved periods do not establish resets. The trigger report keeps price and activity clocks separate. Bid excursions stop at the first observed stop or 120 seconds and include silent periods. They cannot establish fill prices.
- Management. Direct SIM compares two new pressure variants against four alternatives. Two positive-volume green five-second bars followed by a higher-volume red bar may signal an early exit on a subsequent eligible bid. The threshold is experimental. No risk limit is relaxed.
- Recovery. position_recovery.review_recovery checks a trusted SIM checkpoint against a complete batch of timestamped receipts via the existing ownership logic. This diagnostic cannot resume trading. Test real broker recovery separately.
- Statistics. Only fully matched direct SIM comparisons contribute to drawdown, gross R, capture of favourable movement and a one-cent-per-side sensitivity. Drawdown uses realised exit times. No fees or assumed order fills. No results are inferred from missing paths.

## Evidence limits

One day, 43 distinct archives. Of 2,743 candidate minutes, 2,181 had unambiguous comparisons, 560 lacked corresponding history and two had conflicting historical values. All comparable minutes agreed, including 377 idle minutes. No native calibration was verified. No natural handoff passed. All 310 direct simulations were excluded from policy performance. Future verification needs independent volume evidence, matched session history, fresh executable books and continuous exit paths. Keep PAPER and LIVE disabled.

## Event clocks

The review exposes the latest available phase total at decision and price readiness separately. An ADV receipt arriving later cannot supply an earlier RVOL value. Observed bid coverage measures silence from the first price-ready quote until the earlier of 120 seconds or archive end, including the final gap. Two seconds is a diagnostic threshold only. Silence can mean an unchanged quote or missing observations. It cannot prove an executable price.
