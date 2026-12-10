# P12_EVENT_NEWS_SHOCK_CONTINUATION — ALGORITHM (Exhaustive, Certification-Grade)
**Timestamp:** 2026-02-08T01:28:21Z  
**Strategy ID:** P12_EVENT_NEWS_SHOCK_CONTINUATION  
**Intent:** News shock continuation: catalyst-driven momentum with risk controls.  
**Law:** NO PARTIALS. Canon registries must be fully classified and mapped for this strategy.

## 1) Decision pipeline (must be implemented)
1. Build Universe & Stock Selection (policy-owned tunables)
2. Produce Watchlist K → Focus M (deterministic caps)
3. For each Focus symbol: evaluate REQUIRED C_* conditions
4. Activate one or more SF_* setups (allowed only)
5. Run REQUIRED K_* confirmations (+ optional per setup/mode)
6. Fire exactly one XL_* trigger for the chosen setup
7. Emit TradeIntent with SF/XL/C/K/INV trace fields
8. OS engines execute: E2 lifecycle + E3 risk + E5 execution authority
9. Record decision artifact every cycle (E14/M4) regardless of trade/no-trade

## 2) Canon registries (complete classification)
### Setup Families
**ALLOWED:** SF_NEWS_SPIKE, SF_EVENT_CONTINUATION, SF_HALT_RESUME, SF_RANGE_EXPANSION, SF_HIGH_OF_DAY_BREAK  
**DENIED:** SF_MEAN_REVERSION_EXTENSION, SF_LONG_TERM_ACCUMULATION  

### Execution Triggers (XL_*)
**Canonical list:** 00_XL_MICRO_PULLBACK, 01_XL_ORB_BREAK, 02_XL_ORB_RETEST, 03_XL_FLAG_BREAK, 04_XL_FLAG_RECLAIM, 05_XL_VWAP_RECLAIM, 06_XL_EMA_RECLAIM, 07_XL_HOD_BREAK, 08_XL_RANGE_BREAK, 09_XL_ABCD, 10_XL_MEASURED_MOVE, 11_XL_LIQUIDITY_SWEEP_RECLAIM  
**ALLOWED:** 08_XL_RANGE_BREAK, 07_XL_HOD_BREAK, 10_XL_MEASURED_MOVE  
**DENIED (all others):** any XL_* not listed as allowed.

### Conditions (C_*) — REQUIRED baseline
REQUIRED: C_DATA_QUALITY_OK, C_REFERENCE_PRICE_VALID, C_STALE_DATA_REJECT, C_HAS_BID_ASK, C_SPREAD_WITHIN_LIMIT, C_LIQUIDITY_WITHIN_MIN, C_RISK_ENGINE_APPROVED, C_STRATEGY_PERMISSION_OK, C_NO_TRADE_CONTEXT_FALSE, C_MAX_CONSECUTIVE_LOSSES_NOT_REACHED, C_SYMBOL_COOLDOWN_EXPIRED, C_LEVELS_BUILT_OK, C_INVALIDATION_DEFINED, C_SETUP_FAMILY_ACTIVE, C_SESSION_PHASE_ALLOWED, C_TIME_OF_DAY_ALLOWED, C_HALT_STATE_ALLOWED, C_SSR_STATE_ALLOWED  
Strategy may add stricter, setup-specific conditions, but cannot remove any required ones.

### Confirmations (K_*) — REQUIRED baseline
REQUIRED: K_DATA_QUALITY_CONFIRM, K_SPREAD_CONFIRM, K_LIQUIDITY_CONFIRM, K_INVALIDATION_PRESENT_CONFIRM, K_RISK_ENGINE_GREEN_CONFIRM  
Plus per-setup OPTIONAL confirmations (must be declared in policy mapping).

## 3) Entry templates (SF + XL)
Codex must implement explicit templates mapping each allowed SF_* to an allowed XL_* trigger and required K_* confirmations.
No template → no trade.

## 4) Invalidations (INV_*)
Every entry must define invalidation:
- INV_LEVEL_LOSS / INV_RANGE_FAILURE / INV_PATTERN_FAILURE / INV_STRUCTURE_BREAK / INV_VWAP_LOSS as applicable.
Codex must map each SF_* to its invalidation set.

## 5) Mode parity (SIM/PAPER/READ_ONLY/LIVE)
- SIM: full cycle logic, no broker dependency
- PAPER: intents → paper execution provider → DB writes
- READ_ONLY: intents and logs only, no orders
- LIVE: execution authority + risk veto enforced; safe defaults.


## Research replay parameters and invalidations

The explicit long-side research inputs share the existing news, identity, chronology, tradability, volume and opening-session gates. The replay requires a news score of at least 70/100, relative volume of at least 1.8, a last price at least 3% above the previous close, and a spread within the policy limit. The earlier of the opening cutoff and four hours after original publication bounds entry. The quote ask sets the simulated entry reference. Supplied target-R and maximum holding time are replay parameters. Initial risk is the ask less the structural stop. A completed close losing the recorded failure level, a stop hit, a target hit or time expiry can end the replay.

| ID | Evidence used for entry | Stop or failure reference |
|---|---|---|
| S01 | First lower-volume red pullback holds the upper half of the scored advance; a later close clears the pullback high with increased volume. | Pullback low and recovered pivot |
| S02 | A complete post-score local rectangle breaks with a confirmable quote. | Rectangle floor and breakout level |
| S03 | A completed rectangle break precedes a later test of the frozen level; price holds and then clears the retest high. | Retest low and its high |
| S04 | The shared flag measurement qualifies a post-event impulse, consolidation and resistance break. | Flag low and flag resistance |
| S05 | A smaller bullish body on lower volume follows the impulse; the trigger bar expands beyond the impulse range and clears both highs. | Pause low and breakout level |
| S06 | First five completed regular-session minutes form an opening range. First qualifying break over its high also clears the post-news rectangle. | Rectangle floor and higher of opening high or broken resistance |
| S07 | A post-impulse base touches prior-only session VWAP and holds it on the close, then breaks. Separate reclaim variants require a loss, recovery and subsequent continuation. | Hold uses the box floor and resistance. Reclaims use the sweep low and VWAP. |
| S08 | Two completed session-aligned five-minute structures precede the lower-timeframe base. The second period holds a higher low and closes above the first high. | Rectangle floor and the higher-timeframe confirmation level |
| S09 | The first regular-session bar opens at least 3% above the previous close. Price keeps more than half the gap and breaks back above the open and rectangle. | Rectangle floor and opening price or higher broken resistance |
| S10 | Two distinct same-issuer stories have different event and cluster IDs. An explicitly supplied incremental fact appears in the second text and is absent from the first. A qualified initial impulse precedes the second publication. A later rectangle breaks. | Rectangle floor and resistance |

All research variants use the common decision journal in the replay log. The simulator accepts explicit candidate selections. Supplied event facts, thresholds, entry styles, and modeled fills require independent calibration and historical evaluation before any trading release. See the [capability map](STRATEGY_CAPABILITY_MAP.md) for empirical acceptance requirements and source references.

END
