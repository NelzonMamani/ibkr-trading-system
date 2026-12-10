# P17 Time-Based Seasonality

P17 tests whether exposure during a recurring calendar or scheduled event window has earned a repeatable, executable long return relative to comparable control windows. A date by itself cannot activate a trade. This implementation operates on supplied point-in-time research data in SIM.

## Registered family and trigger choices

| Registered family | Activation after a qualified seasonal window opens |
| --- | --- |
| SF_TIME_BASED_SEASONALITY | The current bid exceeds all three preceding marks. |
| SF_MACRO_REGIME_SHIFT | A different benchmark crosses its trailing 20-observation mean from below, and the instrument confirms the three-mark breakout. |
| SF_DAILY_TREND_PULLBACK | Daily marks supply a 20-period EMA. The previous mark was at or below the EMA and the current bid reclaims it. |

The first two use XL_MEASURED_MOVE. The third uses XL_EMA_RECLAIM. These canonical families combine with the hypotheses below. Calendar ranges supply a daily regular-session exposure on each eligible date. Thus a November–April test here measures daily session returns and omits overnight exposure. A published seasonal premium can employ a materially different holding period.

## Selectable research hypotheses

| Source | Selectable variants |
| --- | --- |
| Trading calendar | Weekday, month of year, trading-day ordinal from either end of the month, turn of month, first session of month, last session of month, quarter end, quarter start, year end, year start, January, first five January sessions, November–April, May–October, Santa last five/first two sessions, first half of month, second half of month |
| Contract selection overlays | Prior-year losers in the first five January sessions (negative prior-year return and bottom quintile including ties). Same-month annual-lag cross-sectional selection (unique positive relative-return leader in a declared cohort). |
| Session clock | Opening half hour, midday half hour, closing half hour, same half-hour slot recurrence, close to next open, open to close, first-half-hour predictor for final half hour, ordinary overnight, weekend overnight, holiday overnight |
| Scheduled event | Pre-holiday, post-holiday, monthly expiration session, quarterly expiration session, pre-FOMC 24h, affected index rebalance closing half-hour, pre-earnings 24h, pre-CPI 24h, post-CPI regular-session opening, pre-payroll 24h, post-payroll regular-session opening |

Schedule revisions must be observable at the decision time. Pre-announcement windows intersect regular hours. Post-release candidates additionally require an actual publication receipt. The scheduled expiry flags alone do not establish the direction of any effect. Earnings surprise, index-change prediction and news sentiment require separate strategies.

## Qualification, trade and exit

1. Supply the instrument, hypothesis and immutable historical event/control pairs. Register the model and holdout date before the out-of-sample observations. Include round-trip costs and the number of hypotheses tried.
2. Require five distinct training years and six holdout years, positive net and excess results in both periods, and a one-sided annual sign test with a familywise-adjusted p-value at most 0.05. Historical event/control entry and exit clocks and calendar-day spans must match the target. For several date rules the verifier independently checks event versus control membership. Other labels and the historical data lineage require evidence from the dataset producer.
3. At the exact opening of the selected exposure window, verify a current two-sided, contract-bound quote, the applicable price confirmation and an estimated spread within the study cost budget. Choose the qualifying hypothesis with lowest adjusted p for overlapping signals in the same contract, breaking ties by decision ID. Keep one active window per contract in that strategy instance.
4. Simulate a long fill at the executable ask, capped by displayed shares, cash and stop risk after fees. The stop uses the lowest of the last three preceding marks. The target uses twice the entry-to-stop distance. Later fresh executable bids can close the trade at the stop, the target, an explicit invalidation or expiry. A partial exit requires further bid liquidity. Delayed liquidation can lose more than the modeled stop risk.
5. The research replay does not originate broker orders. Run the synthetic walkthrough from the project root using `python -m tools.p17_seasonal_replay --demo`. Existing retrospective observers and the historical teaching bucket remain distinct from the qualified trade path.

## External evidence and deployment limits

Require point-in-time calendars, membership, corporate-action-adjusted prices, quote sizes, release timestamps and all search trials from the actual research feed. Calendar date flags alone do not authenticate an exchange's official early close. The synthetic data tests validate program behavior. Historical profitability, out-of-sample results on real feeds, short-side execution, portfolio-wide limits, restart reconciliation and broker certification are outside this SIM implementation.
