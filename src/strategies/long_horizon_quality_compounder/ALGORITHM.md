# P19 Long Horizon Quality Compounder

P19 looks for businesses that can sustain attractive returns on their capital and grow value per ordinary share. A quality screen, an affordable executable price, and an entry condition are required for an investment in the offline simulator. P04 Long Horizon Value can identify an inexpensive business with limited reinvestment opportunities; P19 also measures the business economics. The two strategies can select the same issuer.

## Setup choices

| Research group | Implemented choices |
|---|---|
| Returns on capital and operating profitability | Gross profit/assets, persistent ROE, persistent ROA, operating profit/book capital |
| Earnings quality, leverage and strength | Operating cash conversion, low accruals, positive free cash flow, balance-sheet strength, interest coverage, stable operating margin, stable EPS growth, Piotroski strength (at least eight of nine conditions) |
| Growth and capital allocation | Incremental ROIC, productive reinvestment, durable revenue growth, earnings-per-share growth, free-cash-flow-per-share growth, margin resilience, cash-funded net share retirement and covered dividend growth |
| Economic moat evidence | Cost advantage, switching costs, network effects, intangible assets and efficient scale. Each uses its own pair of operating measures over two years plus three annual returns on invested capital at least three percentage points above a dated cost-of-capital estimate. |
| Relative quality | MSCI-inspired quality, Quality Minus Junk-inspired quality, S&P-inspired quality. Each compares a frozen sector cohort using its own metrics, requires a unique leader and binds the selected issuer to the same filing facts used by the strategy. |
| Valuation disciplines | Normalized free cash flow yield, quality at a fair price, valuation pullback at unchanged filing information, conservative zero-growth value discount, and owner earnings yield using disclosed maintenance capex. Each requires separately measured gross profitability, return on assets or productive reinvestment. |

The three registered entry families use priced confirmation from the next eligible exchange opening. Long-term accumulation requires the bid to exceed three preceding adjusted daily closes. Daily pullback requires a previous close at or below the 20-period exponential average followed by an executable reclaim. Macro regime shift requires a separate benchmark to cross its trailing 20-observation mean from below and the stock to confirm above its three preceding closes. The old gross-profit/assets reporting route remains available as a retrospective observation.

## Input and timing

Use the market instrument identity, issuer CIK and a dated, sourced ordinary-share-to-traded-unit mapping. Corporate actions, currency normalization, units, and comparable accounting lines must be established upstream. ADRs require the current ordinary-shares-per-ADR ratio. Under the general operating-company model, the issuer must have a supported point-in-time GICS sector. Banks and real estate require sector-specific valuation and accounting.

Annual statements must be public as of the assessment, with a matching issuer, accession, USD basis, filed period, complete annual intervals and normalized facts. The latest known version for each period takes precedence. Industry disclosures, cash-flow measures, maintenance spending, benchmark returns and competitive operating data are required only by methods which use them. Peer methods require the full declared cohort. Missing data can prevent a new purchase. Simulated market evidence requires consecutive reviewed trading-session closes and a current contract-bound spread and displayed size. An unknown price or empty quote cannot fill shares.

All entries require positive profit and positive free cash flow over the latest three years. By default the price cap is 25 times median operating cash flow after capex per latest diluted ordinary share, scaled to the quoted unit. This multiple and the indicator thresholds are implementation choices. The valuation rules can impose tighter requirements. Where a reference quote supports a valuation pullback, the system requires the same share basis and the same latest public filing.

## Position lifecycle

Buy at the executable ask, constrained by cash, displayed size, estimated round-trip fees, loss budget and the 8% allocation limit. The current modeled price stop uses the lowest of the three most recent adjusted closes. A later qualifying decision may add within those limits. Review the holding on new filings. A documented thesis exit requires two consecutive annual declines in gross profit/assets and a cumulative decline of at least 25%. The 20 fundamental, growth and capital-allocation methods additionally support reassessing the original entry thesis against two subsequent, distinct annual filings. Both filings must have the fields required by the original method and independently show that it failed. Missing facts or one weak year leave that decision unresolved. The 13 valuation, peer and moat choices currently use common stop and profitability review; a specialized thesis exit for these methods remains unverified. A stop or thesis exit sells against fresh bid liquidity until the holding is flat; a gap can exceed the planned stop loss. The thesis and stop are policy choices for simulation.

The multi-issuer replay shares cash across contracts, caps exposure to six positions, prevents duplicate share-class exposure to one issuer, retains unsettled sale proceeds and latches a 1.8% daily loss stop. The single-campaign SQLite store records fills and position state atomically. A separate account-level transaction restores cash, pending settlements, the daily lock, holdings and deduplication across process restarts. A pure session-opening portfolio mark can precede the first purchase. Data supplied for replay must be synthetic under this release. Historical investment performance, source-fed data and IBKR Paper/live execution remain unverified.

## Research references

- [Novy-Marx, The Other Side of Value](https://www.nber.org/papers/w15940) for gross profitability.
- [Ken French Data Library](https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/data_library.html) for operating profitability and its accounting basis.
- [Asness, Frazzini and Pedersen, Quality Minus Junk](https://www.aqr.com/Insights/Research/Working-Paper/Quality-Minus-Junk) for the distinction between profitability, growth, safety and price.
- [Damodaran, Determinants of Growth](https://pages.stern.nyu.edu/~adamodar/New_Home_Page/invfables/growthdeterminants.htm) for reinvestment and its marginal return.
- [MSCI Quality Indexes](https://www.msci.com/indexes/group/quality-indexes) for the ROE, leverage and earnings variability dimensions.

Each named implementation is a measurable research choice. Index-inspired composites and moat proxies do not replicate a provider's index or analyst rating.
