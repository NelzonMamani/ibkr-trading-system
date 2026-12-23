# P20 Regime Adaptive Meta Allocator

P20 makes an internal funding decision for strategy sleeves P01–P19. The decision has a timestamp, measured regime, allowed setup family, sleeve weights and cash weight. The normal SIM strategy runner exposes it through `last_meta_allocation` and returns zero P20 security trade intents. A funded child strategy owns its own trade, quote, direction, position and exit logic. The pre-existing settlement report remains available for examining closed simulated trades.

## Select the regime

Select one of 33 predeclared research methods. Providing a valid input panel does not guarantee a signal. Thresholds, horizons and the mapping to risk-on, neutral or risk-off states are assumptions for testing on US-equity strategies.

| Evidence | Implemented choices | Interpretation |
|---|---|---|
| Benchmark direction and risk | SMA_TREND, ABSOLUTE_MOMENTUM, TREND_EFFICIENCY, DRAWDOWN_RECOVERY | Direction relative to a 200-close average, 63-session momentum, directional path efficiency, or drawdown with a separate recovery threshold |
| Realized risk | VOLATILITY_LEVEL, VOLATILITY_ACCELERATION, DOWNSIDE_VOLATILITY | Absolute realized volatility, recent volatility relative to earlier observations, or downside semideviation |
| Breadth and market structure | BREADTH_PARTICIPATION, CORRELATION_CONTAGION, DISPERSION_BREADTH, QUOTED_LIQUIDITY_STRESS | Frozen-constituent participation, co-movement in a falling market, dispersion conditioned on participation, or quoted spread and displayed depth |
| Option-implied risk | VIX_TERM_STRUCTURE, IMPLIED_REALIZED_SPREAD | SPX VIX/VIX3M shape or VIX relative to trailing SPX realized volatility; these signals allocate equity strategies and do not trade options |
| Growth and inflation | GROWTH_UP_INFLATION_DOWN, GROWTH_UP_INFLATION_UP, GROWTH_DOWN_INFLATION_UP, GROWTH_DOWN_INFLATION_DOWN | Changes in the 12-month rates of industrial production and consumer prices, compared using their publication vintages |
| Credit, yield curve and financial conditions | CREDIT_WIDENING, CREDIT_NARROWING, CURVE_INVERSION, CURVE_NORMALIZATION, FINANCIAL_CONDITIONS_TIGHT, FINANCIAL_CONDITIONS_LOOSE | High-yield spread movement, US 10-year/3-month yield spread transitions, or Chicago Fed NFCI |
| Policy and employment | POLICY_TIGHTENING, POLICY_EASING, LABOR_SAHM_TRIGGER | Fed target upper bound changes or a new real-time Sahm trigger. A cut or normalized curve alone receives neutral treatment |
| Statistical state | HMM_CALM_POSTERIOR, HMM_STRESS_POSTERIOR, CUSUM_UPSHIFT, CUSUM_DOWNSHIFT | Filtered state probabilities or sequential change detection using fixed parameters available before the evidence |
| Agreement across sources | CONSENSUS_RISK_ON, CONSENSUS_RISK_OFF, CONSENSUS_DISAGREEMENT | Independent breadth, credit and filtered-volatility votes. Disagreement across valid inputs selects cash. Missing evidence cannot manufacture a cash vote |

Registered families are SF_HIGH_VOLATILITY_REGIME, SF_LOW_VOLATILITY_REGIME and SF_MACRO_REGIME_SHIFT. Directional volatility methods map their stress and calm signals to the respective first two families. Other signals and neutral transitions use the third. P20 has no registered security execution trigger.

## Decide whom to fund

Supply a dated policy and SIM permissions, each with a sleeve ID, source, validity interval, enabled flag and matching states. P20 cannot fund itself. Portfolio rebalancing runs during a covered regular US session and requires an observable regime. A valid policy controls the amount that can be invested in each state. Defaults are 100%, 50%, and 25% for risk-on, neutral, and risk-off; default sleeve cap is 35%. Caps and unallocated weights leave cash. For example, two equal eligible sleeves have 35% each in risk-on and 12.5% each in risk-off under the defaults.

Select one of 11 weighting methods: EQUAL_WEIGHT, INVERSE_VOLATILITY, INVERSE_DOWNSIDE_RISK, EQUAL_RISK_CONTRIBUTION, CUSTOM_RISK_BUDGET, MINIMUM_VARIANCE, VOLATILITY_TARGET, NET_MOMENTUM_ROTATION, RISK_ADJUSTED_ROTATION, TAIL_LOSS_BUDGET or CASH_RESERVE. Supply comparable, prior-dated, net daily sleeve returns and liquidity information. A sleeve weight selects an internal budget; actual balances may differ when a child already owns securities, turnover is limited, transfers cost money, or liquidity is unavailable.

Optional look-through limits cap aggregate issuer concentration under the supplied dated sleeve holdings. Optional drawdown thresholds pause and release a sleeve using its trailing net return path. Optional conditional studies require a registered model ID matching the detector, year-separated training and holdout observations, same-horizon control periods, net trade costs, benchmark returns and a multiple-testing adjustment. Failed data validation leaves existing positions alone. Explicit revocation or a cash decision can withdraw only unencumbered capital.

## Compare fixed and adaptive targets in simulation

Supply a FixedBenchmark on MetaRequest with positive USD capital and a fraction for every permissioned sleeve. The benchmark must be dated at or before the policy timestamp. Its fractions sum to at most one. Both allocations use the same regime budget, eligible universe, concentration caps and drawdown pauses. A disabled sleeve’s fixed share stays in cash. The adaptive weighting method can further reduce exposure.

Read last_meta_allocation.comparison for per-sleeve USD targets, adaptive minus fixed differences and both cash balances. This measures target differences before transfers, trading costs or realised performance. The runner rejects a benchmark combined with BookExecution so a comparison cannot fund a child or write a journal.

## Execute and reconcile in simulation

A BookExecution supplies the simulated account, dated sleeve marks and optional SQLite journal. Rebalance after observing the state; apply drift and turnover thresholds, transfer charges and funding limits. Demand aligned account NAV and available-capital marks. Journaled transfers are atomic and an exact retry reuses its receipt. A reduced funding target immediately limits fresh child spending, even when turnover limits delay withdrawing free cash. Already filled lots require child liquidation and settlement.

An optional ChildBudget on StrategyRunner.process binds a qualifying synthetic child long-equity intention to the same journal, validates owner, contract and fresh executable quote, and reserves cash for its requested shares and fees. Later observations can produce partial fills, cancel remaining shares and close filled shares at fresh bids. The ledger contains settlement dates, consumed size and remaining reservations. The integrated P19 example exercises this path. Children with other asset classes, multiple legs, missing decision metadata or unverified production authority require their own downstream adapters. Selecting a Pxx sleeve by itself is insufficient to qualify that strategy for broker use.

## Data and validation limits

The research feeds must supply point-in-time market calendars, constituents, adjusted returns, time-stamped publication vintages of macro measurements, matched VIX/SPX series, depth snapshots, child ledger returns, strategy permissions, broker-independent sleeve ownership and settled available capital. The fixtures are synthetic. Walk-forward real-data returns, real-time source reliability, broker paper execution, complete P01–P19 child integration and production release remain unverified.

Selected references include Hamilton, “A New Approach to the Economic Analysis of Nonstationary Time Series and the Business Cycle” (Econometrica, 1989), Moreira and Muir, “Volatility-Managed Portfolios” (Journal of Finance, 2017), Cboe VIX methodology, the Chicago Fed NFCI, the New York Fed yield curve resources, real-time Sahm indicator data, and ALFRED economic vintages. Parameter choices and economic mappings require validation for the actual sleeves.
