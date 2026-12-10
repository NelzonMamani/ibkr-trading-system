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
3. For an offline two-leg round trip use open_from_setup with matching contract IDs, signed whole-share quantities, simultaneous eligible quotes, executable depth, and a valid short locate. The receipt controls the earliest possible entry. The caller owns sizing, inventory and net exposures.
4. Evaluate convergence, divergence limit, relationship invalidation, locate loss and holding-time expiry with exit_reason. close_pair marks both legs on executable sides and subtracts modeled fees and borrow. The borrow approximation uses starting short notional and elapsed days. Dividends, corporate actions, variable borrow, asynchronous partial fills and portfolio collateral need separate models.
5. The ordinary adapter submits zero broker orders. The offline simulator assumes both quoted fills are immediately available. Automated point-in-time universe acquisition, portfolio competition between overlapping pairs, causal walk-forward calibration and real broker two-leg risk management still need separate evidence.

## Source reading

- [Gatev, Goetzmann and Rouwenhorst, Pairs Trading](https://www.nber.org/papers/w7032)
- [Avellaneda and Lee, Statistical Arbitrage in the US Equities Market](https://doi.org/10.1080/14697680903124632)
- [Clegg and Krauss, Pairs trading with partial cointegration](https://doi.org/10.1080/14697688.2017.1370122)
