# P14 Volatility Carry Risk Premium

P14 investigates whether the price paid for volatility insurance exceeds a forecast of its cost over the same horizon. Selling insurance exposes the seller to losses in jumps and turbulent markets. A positive premium forecast can coexist with a large realized loss.

## Family, instrument and outcome

The original governance algorithm allows five contexts. The Python research implementation measures each context using annualized decimal implied volatility and forecast realized volatility. Variance spread is implied volatility squared less forecast realized volatility squared. Inputs must be available at the decision time. Actual future realized volatility belongs in evaluation only.

| Family | Offline qualification |
|---|---|
| SF_LOW_VOLATILITY_REGIME | Positive minimum variance spread and low historical IV rank |
| SF_HIGH_VOLATILITY_REGIME | Positive minimum variance spread and high historical IV rank |
| SF_VOLATILITY_CONTRACTION | Positive minimum spread and declining implied volatility at a common expiry |
| SF_SPREAD_REVERSION | The previously positive spread narrows by the defined minimum while the current spread still qualifies |
| SF_SPREAD_EXPANSION | Spread widens by the defined minimum while the current spread qualifies |

The default rank thresholds of 0.30 and 0.70 and variance thresholds of 0.01 and 0.002 are research conventions. No historical optimization or profitability evidence is claimed. The V2 policy's continuation, reclaim and resolution labels are generic declarations. Keep the canonical P14 families for this analysis.

## Shapes and inputs

- Cash-secured puts require strike collateral. Covered calls require available shares. Buy-writes require cash for the shares. Put and call credit spreads use a protective option at a different strike. A credit collar adds a put floor to covered shares.
- A short straddle uses near-at-the-money put and call strikes at the same level. A short strangle uses separated out-of-the-money strikes. Their call-side loss is unbounded. The iron butterfly and iron condor add protective wings. Each option receipt identifies the contract, symbol, expiry, strike, multiplier, right, executable bid and ask, and observation time.
- The equity-option research API first checks the chosen signal family, then matches underlying quote, option expiry date and contract quotes. It computes a one-package measurement, costs, and whether the supplied cash and shares cover modeled risk. Capital figures refer to supplied research inputs. Shared collateral across simultaneous packages requires portfolio accounting.
- The delta-hedged straddle overlay uses observed deltas, complete subsequent quotes, share-hedge fills at modeled executable prices and fees. Event premium compares a quoted straddle with a forecast matched to its expiry. A positive diagnostic requires independent event and forecast evidence.
- The VX front-month and rolling two-contract models require an independently supplied monthly listing, simultaneous tradable sides, a roll calendar and contract multipliers. Front contango is a curve observation. Forecast profit and positive realized roll returns are separate questions.
- Short variance uses a quoted variance strike and matching forecast/schedule. Long dispersion buys constituent variance and sells index variance using contemporaneous constituents, weights, forecasts and costs. Expiration requires matched settlement receipts.

## Use and limits

Call VolatilityCarryRiskPremiumStrategy.assess_options_offline for the joined equity-option assessment. The institutional, term_structure and hedged_carry modules expose instrument-specific offline methods. Economic outputs are never stock trade intents. A capital flag on a research result represents mathematical coverage of that individual structure only.

The ordinary watchlist continues to decline execution. Lifting that gate requires instrument-level discovery, derivative permissions, qualified option/futures market data, portfolio-aware margin and collateral, combination execution, partial-fill recovery, exercise/assignment handling and broker-backed reconciliation. The replay observations and deterministic unit tests provide no evidence of real fills or historical profitability. Naked and institutional exposures are separate research examples outside cash-only equity trading.

## Research references

- [Cboe BuyWrite Index](https://www.cboe.com/us/indices/dashboard/BXM/) and [Cboe PutWrite Index](https://www.cboe.com/us/indices/dashboard/PUT/) document systematic option-writing constructions.
- [Cboe VIX futures](https://www.cboe.com/tradable_products/vix/vix_futures/) provides contract-market context.
- [Options Industry Council strategies](https://www.optionseducation.org/strategies/all-strategies) describes the rights, obligations and risk profiles of option packages.

## Additional relative-value and overlay choices

COVERED_COMBO combines a covered call with a separately cash-secured put. PUT_SPREAD_COLLAR combines stock, a short call and a protective put spread. A zero-cost instance can be measured by the stand-alone payoff function as a defensive overlay. The joined carry assessment requires positive credit net of modeled opening fees.

FORWARD_VARIANCE_CALENDAR sells the far variance tenor and buys the near tenor at matched start and payment dates. The signed notionals isolate variance during the intervening forward period. The standard forward calculation uses total variance, the difference between far and near tenor times annual variance, divided by the forward duration. It requires executable sides, matched schedules, pre-decision forecast and post-window fixings for evaluation.

SKEW_RISK_REVERSAL evaluates a roughly 25-delta short downside put and long upside call. It compares executable put-minus-call implied volatility with a forecast skew and tests expected intrinsic values after costs. It carries directional exposure even when the absolute entry deltas match. [Cboe risk reversal](https://www.cboe.com/insights/posts/the-power-of-the-risk-reversal/)
