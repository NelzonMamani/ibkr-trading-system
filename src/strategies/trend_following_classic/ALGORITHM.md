# P18 Classic Trend Following

The strategy uses completed, adjusted U.S. equity history to identify a trend, waits for price confirmation, and follows a winning position with a trailing exit. It is long-only and cash-funded in this offline implementation. Trend following can lose repeatedly when markets alternate direction around the entry level.

## The four governed setups

| Setup | Entry |
|---|---|
| Weekly base breakout | On the next week's opening, price clears the completed prior week's high. The existing weekly replay uses XL_RANGE_BREAK. |
| Daily trend pullback | A daily advance retreats without losing support. The existing opening replay waits for an EMA reclaim using XL_EMA_RECLAIM. |
| Range expansion | A selected daily rule fires and the next opening produces a larger one-minute range, increased volume and a close and executable bid above the preceding minute high. XL_RANGE_BREAK confirms. Both prices must also hold above the signal day's low. |
| Key level reclaim | A selected daily rule fires. A completed opening minute closes at or below the previous daily close, then the next minute closes above it with rising volume and the bid confirms. XL_MEASURED_MOVE confirms. |

## Daily rules selectable with either opening confirmation

| Rule group | Selectable choices |
|---|---|
| Moving averages | PRICE_SMA and PRICE_EMA (200 sessions); DUAL_SMA and DUAL_EMA (50/200); TRIPLE_SMA and TRIPLE_EMA (20/50/200) |
| Direction of returns | MACD_SIGNAL (12/26/9); REGRESSION_SLOPE (90 log closes); TIME_SERIES_MOMENTUM (252-session price return); MULTI_HORIZON_MOMENTUM (63/126/252 agreed signs); CASH_EXCESS_12M (compounded stock total return relative to reinvested cash, first session of new month) |
| Range and band breakouts | DONCHIAN_20, DONCHIAN_55, DONCHIAN_252; BOLLINGER_BREAKOUT; KELTNER_BREAKOUT; ATR_BAND_BREAKOUT |
| Turtle variants | TURTLE_S1_20 (previous observed theoretical breakout lost); TURTLE_S1_FAILSAFE_55 (previous winner); TURTLE_S2_55 (independent 55-session system). The daily-bar reconstruction rejects ambiguous price paths. |
| Trailing reversals | SUPERTREND_FLIP and PARABOLIC_SAR_FLIP |
| Directional indicators | DMI_ADX_TREND; AROON_LEADERSHIP; ICHIMOKU_CLOUD_BREAK; ICHIMOKU_TENKAN_KIJUN |
| Price structure | HIGHER_HIGH_HIGHER_LOW; BREAKOUT_RETEST; ORDERLY_PULLBACK_BREAK; RISING_TRENDLINE_BOUNCE; FLAG_CONTINUATION; PENNANT_CONTINUATION; RECTANGLE_CONTINUATION; ASCENDING_TRIANGLE_CONTINUATION |

Return lookbacks, tolerances and confirmations are testable implementation choices. Different speeds of one mechanism can select the same trade. Signals based on historical futures or multi-asset portfolios require their own evaluation on long-only U.S. equities. The January/fixed-month calendar or relative peer ranks are separate strategies.

## What must be known before entry

The normal SIM watchlist accepts ClassicTrendReplayCandidate with a method and one of the two new confirmations. Supply the immutable instrument identity, complete one-minute regular-session history and separately requested daily adjusted OHLCV history, each with matching request, completion, contract and timestamps. The reviewed exchange schedule must cover every historical trading day and the decision session, including early closes. The latest daily bar must be the previous completed session. CASH_EXCESS_12M also requires 13 completed monthly equity and cash-index gross returns, with availability dates, currency and stable benchmark identity.

The opening quote must be current, complete, two-sided and below the strategy spread limit, with executable size. The strategy checks the opening phase, halt/SSR/data-quality conditions, volume and price confirmation. Daily lookbacks exclude unavailable data. An annual Donchian level requires 252 completed reference sessions plus the observations used to establish a fresh transition. Source corporate actions, calendar facts and historical depth require separate real-feed verification.

## From signal to exit

A generated intent includes the family, trigger, method, contract, daily history request, time, invalidation and stop. Overlapping hypotheses get at most one entry per contract per strategy session. Existing weekly and daily pullback receipts keep their priority. The classic offline execution model buys at a later fresh ask, limits size by displayed depth, cash and stop risk after fees, and optionally adds after a favorable half-ATR move up to four total units. It sells at available bids on stop or confirmed trend exit. Partial liquidation keeps the initial exit reason until flat. Classic positions have no fixed profit target. A gap through the stop can exceed the planned loss. The two older intraday replays retain their own fixed-target and session-close conventions.

## Research references

- [Moskowitz, Ooi and Pedersen, Time Series Momentum](https://www.aqr.com/Insights/Research/Journal-Article/Time-Series-Momentum) for instrument-level momentum relative to cash.
- [Faber, A Quantitative Approach to Tactical Asset Allocation](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=962461) for moving-average timing on diversified asset classes.
- [StockCharts, Price Channels](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-overlays/price-channels) for previous-period channel breakouts.
- [StockCharts, Flag and Pennant](https://chartschool.stockcharts.com/table-of-contents/chart-analysis/chart-patterns/flag-pennant) for continuation geometry.
- [StockCharts, Ichimoku Cloud](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-overlays/ichimoku-cloud) for cloud construction and directional crossovers.

Synthetic tests exercise rules and execution behavior. Historical profitability, production universe selection, portfolio-level limits, durable multi-session recovery and IBKR Paper/live execution require separate evidence.
