# P15 Pairs Divergence Reversion

A relationship identifies the pair. A measured relative-price excursion identifies the rich leg and the cheap leg. Convergence after spreads, borrow and fees determines the outcome. A permanent economic break can produce a large loss in both legs together. Historical prices are point-in-time synthetic adjusted closing receipts in this replay.

## Canonical setup and trigger rules

| Catalogue family | Project rule | Allowed trigger |
|---|---|---|
| SF_PAIR_DIVERGENCE | Absolute score crosses the divergence threshold from inside | 08_XL_RANGE_BREAK |
| SF_ZSCORE_EXTREME | Absolute score crosses the more extreme entry threshold from inside | 10_XL_MEASURED_MOVE |
| SF_SPREAD_REVERSION | After an extreme, score returns inside the threshold while retaining its sign | 08_XL_RANGE_BREAK |
| SF_MEAN_REVERSION_SEQUENCE | After an extreme, two successive observations move toward the center on the same side and finish inside threshold | 10_XL_MEASURED_MOVE |

Absolute thresholds of 1 and 2 are configurable research conventions. A positive signed score models selling the left leg and buying the right. The reverse applies to a negative score. Statistical method and entry family are separate selections. Many methods can flag a single divergence. The caller must select one exposure for capital accounting.

## Research choices

| Method | Formation and dislocation |
|---|---|
| DISTANCE_NORMALIZED | Rebase both formation paths, compare spread with its historical center and dispersion. rank_distance_universe evaluates every unordered pair in a supplied point-in-time universe with synchronized, independently qualified formation receipts, ranking the squared distance with a stable tie break. |
| LOG_RATIO | Compare log left/right with its historical center and standard deviation. |
| ROBUST_LOG_RATIO | Use median and scaled median absolute deviation after prior two-sided reversion evidence. |
| EMPIRICAL_RATIO_TAIL | Convert historical rank in the ratio distribution to a normal-score tail, after prior two-sided reversion evidence. |
| STATIC_OLS | Fit a positive hedge in price levels and standardize held-out residuals. |
| ENGLE_GRANGER | Add a two-stage relationship screen with unit-root checks and a zero-augmentation-lag residual test using finite-sample critical values. |
| OU_EQUILIBRIUM | A positive log-price hedge, mean-reverting AR coefficient and formation-length-relative half-life qualify the equilibrium model. |
| KALMAN_INNOVATION | Score the prediction error using the hedge estimate available before the observation, then update the estimate. |
| PARTIAL_COINTEGRATION_FILTER | A grid-profile approximation separates a persistent residual component from a reverting component, checked against a random-walk baseline. |
| GAUSSIAN_COPULA | Paired returns must show opposing conditional tail deviations on a Gaussian copula calibrated on formation data. |
| SECTOR_RESIDUAL | Use a third, independently bound sector price history to remove common-factor exposure before measuring the residual gap. |
| PCA_RESIDUAL | Use point-in-time peer histories and a formation-estimated principal component to measure relative residual displacement. |
| SHARE_CLASS_PARITY | Compare two related share lines at executable sides after validating contemporaneous economic entitlement. |
| ADR_LOCAL_PARITY | Compare a depositary receipt with local underlying shares using verified ratio, two-sided FX and overlapping fresh quotes. |
| SAME_BENCHMARK_ETF_BASIS | Compare two same-benchmark fund quotes against synchronized per-share fund valuations and exposures. |

The three economic parity choices use economic_divergence directly. They measure a cost-adjusted basis with supplied legal/economic reference facts. They do not produce standardized historical scores. ADR and overseas legs are research exposures outside the US-stock-only mandate.

## Replaying entry and exit

1. Supply two distinct instruments and separately retained formation and later adjusted-close outcome receipts. Extra factor or peer instruments need aligned, contract-bound receipts on the same exchange sessions. The formation data must have been available by the first outcome session open.
2. Select a method and catalogue family with PairSetupRequest. The normal StrategyRunner.process in SIM can log the signal. assess_pair_setup also returns its identity, sign and timestamps. The existing measure_pair_spread_reentry path retains its original one-sided semantics.
3. For a fixed-size synthetic round trip use `open_from_setup`, `exit_reason` and `close_pair`. The two executable quotes and short locate must qualify together. The economic replay helper separately binds eligible USD parity signals to identified USD receipts.
4. For asynchronous fill replay, use `managed_replay.admit_replay_batch` with a persistent `PairJournal`, quote inputs and explicit risk budget. Simulated shorting defaults off. The highest-priority compatible signal can own one opportunity per unordered pair/session. Contradictory directions suppress that opportunity. Admission sizes whole-share hedge blocks and reserves both legs within a single database transaction. Active reservations consume cash, gross and symbol limits, short locate and same-side depth. Model-derived ratios are available for the distance, log-ratio and static regression variants. Other models require an explicit share hedge. Re-form on changes in corporate-action basis.
5. Replay identified executions with `record_fill`. The journal deduplicates executions across restarts. Poll `on_clock` using the simulation clock. An incomplete entry reaching its deadline enters cancellation. Both entry orders require terminal evidence before an unwind can start. `PairState.unwind` reports outstanding quantities. Supply exit executions and an independently attributed two-leg position snapshot to `reconcile`. Capacity remains reserved until flat receipts reconcile. Conflicting evidence quarantines the opportunity and blocks further admissions.
6. Signals and synthetic receipts alone never send broker orders. The managed journal records execution cash flows; the separate complete-quote valuation estimates commissions and borrow. Broker event adapters, borrow changes, dividends, corporate-action cash flows, changing collateral and observed paper fills still require evidence. Cross-currency economic signals need a separate currency and settlement model.

## Reproducing the offline evaluation

Run `python -m tools.p15_walk_forward --demo` from the repository root. See [the input guide](WALK_FORWARD.md) to replay supplied synthetic fixtures. Pair ranking uses only the formation snapshot. The fixed-horizon evaluation models both sides of both trades and freezes later entries when a prior exit cannot be priced. Its synthetic results verify the code path. A survivorship-aware historical evaluation with point-in-time quotes, corporate actions and borrow is still open.

## Source reading

- [Gatev, Goetzmann and Rouwenhorst, Pairs Trading](https://www.nber.org/papers/w7032)
- [Avellaneda and Lee, Statistical Arbitrage in the US Equities Market](https://doi.org/10.1080/14697680903124632)
- [Clegg and Krauss, Pairs trading with partial cointegration](https://doi.org/10.1080/14697688.2017.1370122)
