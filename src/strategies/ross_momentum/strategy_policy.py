from src.strategies.ross_momentum.policy_models import (
    CatalystModelV2,
    CandleAndVolumeEvidenceModelV2,
    ConfirmationSpecV2,
    DataRequirementsV2,
    ExecutionModelV2,
    FloatModelV2,
    GapModelV2,
    ExitModelV2,
    ExitRuleV2,
    IntentContractV2,
    LiquiditySanityModelV2,
    IntrabarCadenceRuleV2,
    IntrabarExecutionModelV2,
    IntrabarPhaseSpecV2,
    IntrabarSafetyThrottleV2,
    IntrabarTimeframeMapV2,
    ImpulseQualificationAndMeasurementLawV2,
    IntrabarExitOverrideLawV2,
    MomentumWeaknessAndExitLawV2,
    ModeSemanticsV2,
    PatternCatalogV2,
    PatternSpecV2,
    PremarketFilterSpecV2,
    PremarketLevelSpecV2,
    PremarketPreparationModelV2,
    PositionManagementV2,
    PullbackWeaknessTierModelV2,
    PriceModelV2,
    RankingModelV2,
    RelativeVolumeModelV2,
    RiskModelV2,
    SymbolRotationLawV2,
    SafetyModelV2,
    SafetyRuleV2,
    SessionReferenceLawV2,
    SessionSemanticsV2,
    SetupFamiliesV2,
    SetupFamilySpecV2,
    StrategyIdentityV2,
    StrategyPolicyV2,
    StockSelectionLawV2,
    StructuralImpulseDetectionModelV2,
    StructureModelV2,
    TrailingModelV2,
    TrailingRuleV2,
    TriggerEntrySpecV2,
    VolumeDominanceProxyModelV2,
    VolumeModelV2,
    TriggerModelV2,
)
from src.strategies.ross_momentum.selection_plans import ScannerPlan

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Optional, Sequence

from src.scanner.result_models import CandidateMetrics
from src.market_data.session_pct_change import normalize_session_label

# Newly authorized project policy (7 November 2026), native long ORB only.
# Descriptive intent objective after existing detector/trigger gates; no numeric
# take-profit, level projection, exit or recurring-management instruction.
ORB_DESCRIPTIVE_OBJECTIVE = "Continuation above the completed opening-range high."

# Newly established project policy (8 November 2026), successful native long
# HOD only under its existing detector/registered-trigger gates. Descriptive:
# no projected price, numeric take-profit, exit or management instruction.
HOD_DESCRIPTIVE_OBJECTIVE = "Continuation above the established regular-session high of day."


# Newly authorized project policy (8 November 2026, explicit user decision).
# Each descriptive objective applies only after its genuine native detector,
# OWN registered trigger, complete structural contract and existing admission/
# risk gates pass. Numeric TP remains None. These supply NO stop, exit,
# reduction, trailing or recurring-management policy and are not historical
# Ross quotations. Declaring a constant does not enable a detector or route.
# In particular Range/Triangle/Pennant generic continuation placeholders remain
# blocked until genuine measured geometry and complete contracts are proved.
OPENING_DRIVE_DESCRIPTIVE_OBJECTIVE = "Continuation of the confirmed opening drive."
CUP_HANDLE_DESCRIPTIVE_OBJECTIVE = "Continuation above the measured cup resistance after handle confirmation."
EMA_PULLBACK_DESCRIPTIVE_OBJECTIVE = "Continuation after the confirmed pullback and reclaim of EMA support."
VWAP_PULLBACK_DESCRIPTIVE_OBJECTIVE = "Continuation after the confirmed pullback and reclaim of VWAP."
# Explicit user scoring-development authorization (8 November 2026):
# inspect confidence semantics and comparability before replacing the two
# native fixed 0.58 values. They are heuristics, never probabilities.
# Use measured, non-overlapping formation/pullback/volume/own-occurrence
# confirmation evidence, with documented missing-data rules, weights and
# rationale, and separate development/validation scenarios. Keep the 0.64
# admission minimum and every other gate unchanged. No constant uplift or
# weight tuning to desired admission outcomes. If comparable scoring cannot
# be justified, retain the PAPER veto.
# Investigation outcome (8 November 2026): retain native .58/.64 veto. Native
# confidence has heterogeneous fixed/formula heuristics and no shared feature-
# strength rubric at .64. TriggerQualityEngine is a different ranking/capital
# score; pullback weakness tiers are spec-only, not native-confidence weights.
# No replacement weights or active score are justified by available evidence.
# Reopening requires an explicit comparable ordinal rubric and a separately
# frozen validation set, preserving occurrence-bound confirmation and avoiding
# duplicated source/execution volume or geometry credit. See SAME checkpoint/
# handoff evidence; these heuristic values are not probabilities.
THREE_BAR_PULLBACK_DESCRIPTIVE_OBJECTIVE = "Continuation above the measured three-bar pullback high."
SECOND_PULLBACK_DESCRIPTIVE_OBJECTIVE = "Continuation above the measured second pullback high."
TREND_CONTINUATION_STAIR_STEP_DESCRIPTIVE_OBJECTIVE = "Continuation of the confirmed stair-step trend."
RANGE_BREAK_DESCRIPTIVE_OBJECTIVE = "Continuation above the measured rectangle range high."
ASCENDING_TRIANGLE_DESCRIPTIVE_OBJECTIVE = "Continuation above the measured flat resistance after rising lows."
PENNANT_DESCRIPTIVE_OBJECTIVE = "Continuation above the measured pennant boundary after impulse and compression."


@dataclass(frozen=True)
class RangeMeasurementSpec:
    """New project calibration, not Ross quotations or confidence weights.

    Conservative rectangle subset: six consecutive completed bars with BOTH
    boundaries flat within 10% of measured height. Height must be 0.2%-4% of
    resistance: excludes zero-width noise and very broad containers. Every
    bar participates in both boundary checks, so generic rising-close or
    rising-low triangle geometry cannot substitute for a measured rectangle.
    Only the latest completed window on one New York date is eligible; no
    stale-origin revival. Confirmation expires after one primary interval and
    requires a completed execution close strictly above the measured high,
    with same-stream volume greater than the formation baseline. These are
    explicit project engineering calibrations, not empirical performance claims.
    Numeric relative tolerance only absorbs floating error at inclusive geometry
    boundaries; it never softens strict execution price/volume comparisons.
    Native confidence remains .58; this specification grants no PAPER uplift.
    """
    formation_bars: int = 6
    confirmation_window_bars: int = 1
    boundary_tolerance_fraction: float = 0.10
    numeric_relative_tolerance: float = 1e-12
    minimum_height_fraction: float = 0.002
    maximum_height_fraction: float = 0.04


@dataclass(frozen=True)
class TriangleMeasurementSpec(RangeMeasurementSpec):
    """New project calibration: flat resistance and three confirmed rising lows.

    Seven completed bars establish three strict local swing lows, each bounded
    on both sides. Minimum rise is 5% of measured triangle height; the stop is
    the latest establishing swing low, not the lowest low of the entire window.
    Shared quote-scale/flatness/freshness tolerances are engineering parameters,
    not transferred Ross authority or a comparable confidence model.
    """
    formation_bars: int = 7
    minimum_swing_rise_fraction: float = 0.05
    minimum_swing_points: int = 3


@dataclass(frozen=True)
class PennantMeasurementSpec:
    """New project calibration: three-bar impulse then five-bar compression.

    The pole has rising green closes/highs/lows and >=1% net advance. Compression
    stays at/below the pole high and strictly above the pole low, with
    strictly falling highs/rising lows and
    positive width. Entry fixes the last completed upper-boundary high; no
    moving line extrapolation. Stop excludes the pole low. Volume confirmation
    uses the compression's execution-stream baseline, not pole/source volume.
    No confidence uplift, exit rule or empirical performance claim.
    """
    pole_bars: int = 3
    compression_bars: int = 5
    minimum_pole_advance_fraction: float = 0.01
    confirmation_window_bars: int = 1
    numeric_relative_tolerance: float = 1e-12

    @property
    def formation_bars(self):
        return self.pole_bars + self.compression_bars


POLICY_V2 = StrategyPolicyV2(
    identity=StrategyIdentityV2(name="ROSS_MOMENTUM", strategy_id="P01"),
    selection_plan=ScannerPlan(
        universe_source="IBKR_TOP_GAINERS",
        ibkr_scan_code="TOP_PERC_GAIN",
        top_n=50,
        watchlist_limit_k=15,
        focus_limit_m=5,
        policy_name="ROSS_MOMENTUM",
        gating_profile="ROSS_MOMENTUM_5_PILLARS_AND_TRADABILITY",
        session_allowlist=("PRE", "RTH", "AH"),
    ),
    mode_semantics=ModeSemanticsV2(
        sim_notes="SIM allowed; strategy emits paper-safe decision/trade intents only.",
        paper_notes="PAPER allowed with same policy constraints as SIM.",
        read_only_notes="READ_ONLY permits selection/ranking artifacts but blocks executable order intents.",
        live_notes="LIVE semantics are documented in policy only; runtime wiring is intentionally deferred.",
    ),
    session_semantics=SessionSemanticsV2(
        sessions=("PRE", "RTH", "AH", "OVN"),
        market_closed_semantics="CLOSED phase maps to non-trading behavior; no new entries are permitted.",
    ),
    risk_model=RiskModelV2(
        max_position_pct=0.1,
        daily_loss_limit=0.02,
        max_open_positions=10,
        notes=(
            "Ross-specific risk constraints include max_consecutive_losses=3, optional max_trades_per_symbol=None, "
            "optional max_reentries_per_symbol=None, and risk-overlay filters (LONG-only, gap/float/rvol/confidence, "
            "cooldown, max attempts). Gap/halt/slippage are controlled via gates, structure stops, and explicit pause/halt rules."
        ),
    ),
    execution_model=ExecutionModelV2(
        preferred_order_types=("LIMIT",),
        allow_market_orders=False,
        allow_extended_hours=True,
        notes=(
            "Spec-only constraints: scanner/session gates run first; entries are breakout/reclaim triggers with structure stops. "
            "Routing constraints are intentionally declarative and not wired in this migration."
        ),
    ),
    intent_contract=IntentContractV2(
        emitted_intents=("DECISION_INTENT", "TRADE_INTENT", "RISK_DECISION"),
        emitted_artifacts=(
            "strategy_decision",
            "watchlist_selection",
            "focus_selection",
            "pattern_evaluation_summary",
            "risk_overlay_decision",
        ),
        notes="Ranking intent name for scanner selection is ROSS_MOMENTUM_STOCK_SELECTION.",
    ),
    setup_families=SetupFamiliesV2(
        families=(
            SetupFamilySpecV2("GAP_GO", "Gap & Go", "High RVOL catalyst runner breaks premarket/open levels.", ("DAILY", "5MIN", "1MIN", "10SEC")),
            SetupFamilySpecV2("ORB", "Opening Range Breakout", "Break and hold above opening range high.", ("5MIN", "1MIN", "10SEC")),
            SetupFamilySpecV2("FIRST_PULLBACK", "First Pullback / First Flag", "First controlled pullback after impulse for continuation.", ("5MIN", "1MIN", "10SEC")),
            SetupFamilySpecV2("MICRO_PULLBACK", "Micro Pullback", "Confirmed native profile: 1-3 red/doji pause bars, or one green lower-wick hammer recognized by existing shared candle evidence, "
                "followed by strict continuation above the measured pause high. The green variant stays below the prior impulse high and holds EMA9 at its low. "
                "Existing impulse, depth, completion, confirmation and volume/confidence laws remain; hammer evidence alone is not an entry. "
                "Legacy two-bar armed-readiness and the relationship-scoped Bull/Micro management profile remain distinct.", ("1MIN", "10SEC")),
            SetupFamilySpecV2("BULL_FLAG", "Bull Flag / Tight Flag", "Impulse plus tight consolidation breakout.", ("5MIN", "1MIN")),
            SetupFamilySpecV2("KEY_LEVEL_BREAK", "Break of Key Level", "Premarket high, HOD, whole/half dollar, prior day, or multi-day level break.", ("DAILY", "5MIN", "1MIN")),
            SetupFamilySpecV2("ABCD", "ABCD Continuation", "Measured move continuation after pullback.", ("5MIN", "1MIN")),
            SetupFamilySpecV2("CUP_HANDLE", "Cup & Handle", "Rounded base and handle breakout.", ("5MIN", "1MIN")),
            SetupFamilySpecV2("MOMENTUM_RECLAIM", "Momentum Reclaim", "Reclaim the higher available VWAP/EMA9 after a close below it in the preceding three bars; strict close above confirms. "
                "Project measurement: stop/invalidation is the minimum low of those same three shakeout bars, never a generic PMH/PML anchor. "
                "Registered execution requires a fresh cross from at/below to strictly above with the shakeout low intact. "
                "Prior swing high is descriptive only; numeric TP remains None. MOMENTUM_RECLAIM normalizes to VWAP_RECLAIM_CONTINUATION.", ("1MIN", "10SEC")),
            SetupFamilySpecV2("PREMARKET_HIGH_BREAK", "Premarket High Break", "Reclaim and hold above premarket high.", ("PRE", "RTH", "1MIN", "10SEC")),
            SetupFamilySpecV2("HALT_RESUME", "Halt Resume Continuation", "Post-halt continuation only when liquidity and structure stabilize.", ("1MIN", "10SEC")),
            SetupFamilySpecV2("PARABOLIC_EXHAUSTION", "Parabolic Exhaustion", "Exit/avoid family used to de-risk rather than initiate entries.", ("1MIN", "5MIN")),
            SetupFamilySpecV2("GAP_FILL", "Gap Fill Reversal", "Existing PatternCatalog RISK role: measured opening-gap prior-close reversal context only. No approved entry, automatic exit or universal veto. Genuine same-day completed opening facts and later completed test/confirmation are required; missing origin is unavailable, not an inferred gap. Any selective entry/management policy remains unresolved.", ("PRE", "RTH", "5MIN", "1MIN")),
            SetupFamilySpecV2("GAP_CONTINUATION", "Gap Continuation", "Gap holds and continues after initial consolidation; continuation bias.", ("PRE", "RTH", "5MIN", "1MIN", "10SEC")),
            SetupFamilySpecV2("OPENING_DRIVE", "Opening Drive", "Strong open trend day start; aggressive early momentum regime.", ("RTH_OPEN", "1MIN", "10SEC")),
            SetupFamilySpecV2("OPENING_FAKEOUT", "Opening Fakeout / Failed ORB", "ORB break fails and reverses; avoid/bail logic.", ("RTH_OPEN", "1MIN", "10SEC")),
            SetupFamilySpecV2("FAILED_ORB_FAKEOUT", "Failed ORB Fakeout Warning",
                "Warning/caution only. Existing native SHORT geometry is denied as an entry in long-only Ross; "
                "no long entry or automatic dispatched exit policy is created.", ("RTH", "1MIN", "10SEC")),
            SetupFamilySpecV2("CONSOLIDATION_BREAKOUT", "Consolidation Breakout", "Breakout from tight range with volume expansion.", ("5MIN", "1MIN", "10SEC")),
            SetupFamilySpecV2("FLAT_TOP_BREAKOUT", "Flat Top Breakout", "Repeated resistance tests then break; classic momentum continuation.", ("5MIN", "1MIN", "10SEC")),
            SetupFamilySpecV2("ASCENDING_TRIANGLE", "Ascending Triangle", "NEW user project policy (8 November 2026): genuine completed flat resistance and rising lows; entry above measured resistance; "
                "structural stop/invalidation at the latest completed rising swing low establishing the triangle. Strict close-above and same-stream volume confirmation. "
                "Numeric TP=None; no reduction, trailing, recurring-management or operational authority. Measurement tolerances are explicit project calibration, not Ross quotations. "
                "The generic continuation placeholder remains non-actionable until genuine measured geometry and all existing gates pass.", ("5MIN", "1MIN")),
            SetupFamilySpecV2("PENNANT", "Pennant", "NEW user project policy (8 November 2026): genuine completed impulse and compression; entry above the measured upper compression boundary; "
                "structural stop/invalidation at the lowest completed compression low, excluding the impulse/pole low. Strict close-above and same-stream volume confirmation. "
                "Numeric TP=None; no reduction, trailing, recurring-management or operational authority. Measurement tolerances are explicit project calibration, not Ross quotations. "
                "The generic continuation placeholder remains non-actionable until genuine measured geometry and all existing gates pass.", ("5MIN", "1MIN")),
            SetupFamilySpecV2("RANGE_BREAK", "Range / Rectangle Breakout", "NEW user project policy (8 November 2026): genuine completed measured rectangle; entry above its measured high; "
                "structural stop/invalidation at its measured low. Strict close-above and same-stream volume confirmation. Numeric TP=None; "
                "no reduction, trailing, recurring-management or operational authority. Measurement tolerances are explicit project calibration, not Ross quotations. "
                "The generic continuation placeholder remains non-actionable until genuine measured geometry and all existing gates pass.", ("5MIN", "1MIN")),
            SetupFamilySpecV2("HOD_BREAK", "High of Day Break", "HOD break continuation; key Ross momentum behavior.", ("RTH", "1MIN", "10SEC")),
            SetupFamilySpecV2("EMA_PULLBACK", "EMA Pullback", "Pullback to EMA9/EMA20 then reclaim; continuation entry context.", ("5MIN", "1MIN", "10SEC")),
            SetupFamilySpecV2("VWAP_PULLBACK", "VWAP Pullback", "Pullback to VWAP then reclaim; continuation entry context.", ("5MIN", "1MIN", "10SEC")),
            SetupFamilySpecV2("THREE_BAR_PULLBACK", "Three-Bar Pullback", "Three-bar pullback continuation variant.", ("1MIN", "10SEC")),
            SetupFamilySpecV2("TREND_CONTINUATION_STAIR_STEP", "Trend Continuation (Stair-Step)", "Higher-lows continuation sequence.", ("5MIN", "1MIN")),
            SetupFamilySpecV2("SECOND_PULLBACK", "Second Pullback", "Second pullback continuation following first pullback.", ("5MIN", "1MIN", "10SEC")),
        )
    ),
    pattern_catalog=PatternCatalogV2(
        patterns=(
            PatternSpecV2("P_PREMKT_BREAK", "Premarket High Break", "EXECUTION", "Entry setup pattern implemented in registry."),
            PatternSpecV2("P_ORB", "Opening Range Breakout", "EXECUTION", "Entry setup pattern implemented in registry."),
            PatternSpecV2("P_MICRO_PULLBACK", "Micro Pullback", "EXECUTION", "Entry and re-entry continuation pattern."),
            PatternSpecV2("P_BULL_FLAG", "Bull Flag", "EXECUTION", "Continuation pattern after impulse."),
            PatternSpecV2("P_CONSOLIDATION_BREAK", "Consolidation Breakout", "EXECUTION", "Tight range break expansion."),
            PatternSpecV2("P_FAILED_BREAKOUT", "Failed Breakout", "RISK", "Failure warning pattern and short-side caution context."),
            PatternSpecV2("C_LONG_UPPER_WICK", "Long Upper Wick / Topping Tail", "SINGLE_CANDLE", "Pause/Halt warning evidence for topping risk."),
            PatternSpecV2("C_MARUBOZU", "Marubozu", "SINGLE_CANDLE", "Breakout strength evidence tag."),
            PatternSpecV2("C_ENGULFING", "Engulfing", "MULTI_CANDLE", "Momentum confirmation evidence tag."),
            PatternSpecV2("C_THREE_SOLDIERS_CROWS", "Three Soldiers / Crows", "MULTI_CANDLE", "Momentum or reversal evidence tag."),
            PatternSpecV2("P_GAP_FILL_REVERSAL", "Gap Fill Reversal", "RISK", "Gap fill reversal context."),
            PatternSpecV2("P_OPENING_DRIVE", "Opening Drive", "EXECUTION", "Strong open trend start."),
            PatternSpecV2("P_FAILED_ORB_FAKEOUT", "Failed ORB / Opening Fakeout", "RISK", "ORB fakeout context."),
            PatternSpecV2("P_HOD_BREAK", "High of Day Break", "EXECUTION", "HOD break continuation."),
            PatternSpecV2("P_RANGE_BREAKOUT", "Range / Rectangle Breakout", "EXECUTION", "Box/range breakout."),
            PatternSpecV2("P_FLAT_TOP_BREAKOUT", "Flat Top Breakout", "EXECUTION", "Repeated resistance then break."),
            PatternSpecV2("P_ASCENDING_TRIANGLE_BREAKOUT", "Ascending Triangle Breakout", "EXECUTION", "Rising lows into resistance."),
            PatternSpecV2("P_PENNANT_BREAK", "Pennant Break", "EXECUTION", "Pennant continuation breakout."),
            PatternSpecV2("P_EMA_PULLBACK", "EMA Pullback", "EXECUTION", "EMA9/20 pullback reclaim."),
            PatternSpecV2("P_VWAP_PULLBACK", "VWAP Pullback", "EXECUTION", "VWAP reclaim continuation."),
            PatternSpecV2("P_THREE_BAR_PULLBACK", "Three-Bar Pullback", "EXECUTION", "Three-bar pullback continuation."),
            PatternSpecV2("P_TREND_CONTINUATION_STAIR_STEP", "Trend Continuation (Stair-Step)", "EXECUTION", "Higher-lows continuation."),
            PatternSpecV2("P_SECOND_PULLBACK", "Second Pullback", "EXECUTION", "Second pullback continuation."),
            PatternSpecV2("P_LIQUIDITY_SWEEP_RECLAIM", "Liquidity Sweep Reclaim", "EXECUTION", "Stop-run then reclaim."),
            PatternSpecV2("P_CLIMAX_TOP", "Climax Top", "RISK", "Exhaustion/climax behavior."),
            PatternSpecV2("P_VOLUME_CLIMAX", "Volume Climax", "RISK", "Volume spike exhaustion context."),
        )
    ),
    trigger_model=TriggerModelV2(
        entries=(
            TriggerEntrySpecV2("T_MICRO_RECLAIM", "BREAKOUT_RECLAIM", "Enter on first green candle breaking last red high after 2-3 red pullback bars.", ("OPENING_DRIVE", "MIDDAY", "LATE_DAY")),
            TriggerEntrySpecV2("T_PULLBACK_HIGH_BREAK", "PULLBACK_CONTINUATION", "Enter on pullback high reclaim or break of prior candle high.", ("RTH", "PRE")),
            TriggerEntrySpecV2("T_ORB_BREAK", "OPENING_RANGE_BREAK", "Enter on break above opening range high with hold.", ("RTH_OPEN",)),
            TriggerEntrySpecV2("T_ORB_1M", "OPENING_RANGE_BREAK", "ORB 1-minute variant: break and hold above 1M opening range high; executes under OPENING_DRIVE intrabar law.", ("OPENING_DRIVE",)),
            TriggerEntrySpecV2("T_ORB_5M", "OPENING_RANGE_BREAK", "ORB 5-minute variant: break and hold above 5M opening range high; executes under OPENING_DRIVE intrabar law.", ("OPENING_DRIVE",)),
            TriggerEntrySpecV2("T_GAP_AND_GO_IMMEDIATE", "GAP_AND_GO_IMMEDIATE", "Immediate momentum continuation at/through PMH-ORH without requiring 1M candle close; intrabar entries allowed during OPENING_DRIVE.", ("OPENING_DRIVE",)),
            TriggerEntrySpecV2("T_STARTER_POSITION_ANTICIPATION", "STARTER_POSITION_ANTICIPATION", "Optional small starter position before full confirmation when catalyst+liquidity+structure align; spec-only and calibration dependent.", ("OPENING_DRIVE", "MORNING_MOMENTUM")),
            TriggerEntrySpecV2("T_BREAKOUT_OR_BAILOUT", "BREAKOUT_OR_BAILOUT", "Failure-fast doctrine: if breakout rejects/fails to hold trigger structure, bail out immediately and prevent hope-holding.", ("OPENING_DRIVE", "MORNING_MOMENTUM", "MIDDAY")),
            TriggerEntrySpecV2("T_KEY_LEVEL_BREAK", "LEVEL_BREAK", "Enter on break of PMH/HOD/flag high/whole-half dollar with momentum.", ("PRE", "RTH", "AH")),
            TriggerEntrySpecV2("T_RECLAIM", "VWAP_EMA_RECLAIM", "Enter on reclaim of VWAP/EMA9/EMA20 with continuation structure.", ("RTH", "AH")),
            TriggerEntrySpecV2("T_ORB_RETEST", "OPENING_RANGE_RETEST", "Enter on successful retest/hold of OR high after initial break.", ("OPENING_DRIVE", "MORNING_MOMENTUM")),
            TriggerEntrySpecV2("T_FLAG_BREAK", "FLAG_BREAK", "Enter on break above flag/coil high with volume expansion.", ("OPENING_DRIVE", "MORNING_MOMENTUM", "MIDDAY")),
            TriggerEntrySpecV2("T_FLAG_RECLAIM", "FLAG_RECLAIM", "Enter on reclaim of flag high after brief flush.", ("OPENING_DRIVE", "MORNING_MOMENTUM", "MIDDAY")),
            TriggerEntrySpecV2("T_HOD_BREAK", "HOD_BREAK", "Enter on high-of-day break with momentum confirmation.", ("RTH_OPEN", "OPENING_DRIVE", "MORNING_MOMENTUM", "POWER_HOUR")),
            TriggerEntrySpecV2("XL_HOD_BREAK_FAST", "HOD_BREAK_FAST", "First valid HOD break is tradeable when price trades above level with lightweight volume confirmation.", ("PRE", "RTH_OPEN", "MORNING_MOMENTUM", "POWER_HOUR")),
            TriggerEntrySpecV2("XL_PREMARKET_HIGH_BREAK_FAST", "PMH_BREAK_FAST", "First valid PMH break is tradeable with direct price-level logic and RVOL context; deep pattern stack is optional.", ("PRE", "RTH_OPEN", "MORNING_MOMENTUM")),
            TriggerEntrySpecV2("XL_FIRST_PULLBACK_BREAK_FAST", "PULLBACK_BREAK_FAST", "First pullback high break is tradeable on direct reclaim/break with lightweight confirmation.", ("RTH_OPEN", "MORNING_MOMENTUM", "MIDDAY")),
            TriggerEntrySpecV2("T_RANGE_BREAK", "RANGE_BREAK", "Enter on range boundary break with confirmation.", ("OPENING_DRIVE", "MORNING_MOMENTUM", "MIDDAY", "POWER_HOUR")),
            TriggerEntrySpecV2("T_ABCD", "XL_ABCD_CONTINUATION", "Enter on ABCD continuation trigger.", ("MORNING_MOMENTUM", "MIDDAY", "POWER_HOUR")),
            TriggerEntrySpecV2("T_MEASURED_MOVE", "MEASURED_MOVE", "Measured-move continuation trigger.", ("MORNING_MOMENTUM", "MIDDAY", "POWER_HOUR")),
            TriggerEntrySpecV2("T_LIQUIDITY_SWEEP_RECLAIM", "LIQUIDITY_SWEEP_RECLAIM", "Flush/stop-run then reclaim key level.", ("OPENING_DRIVE", "MORNING_MOMENTUM")),
        ),
        confirmations=(
            ConfirmationSpecV2("C_VOLUME_EXPANSION", "Breakout volume should exceed pullback/consolidation volume."),
            ConfirmationSpecV2("C_RVOL_IN_PLAY", "Relative volume and in-play gates must pass for candidate eligibility."),
            ConfirmationSpecV2("C_SPREAD_CONFIRM", "Spread must remain within tradable bounds to avoid adverse execution quality."),
            ConfirmationSpecV2("C_LIQUIDITY_CONFIRM", "Liquidity must be sufficient for intended size without destabilizing fills."),
            ConfirmationSpecV2("C_LEVEL_HOLD", "Breakout/reclaim level should hold after trigger rather than immediately fail."),
            ConfirmationSpecV2("C_BREAK_AND_HOLD", "Valid expansion requires break and hold behavior, not a one-tick poke through level."),
            ConfirmationSpecV2("C_RETEST_CONFIRM", "Retest behavior should confirm continuation when setup logic expects a pullback check."),
            ConfirmationSpecV2("C_NO_PARABOLIC_EXHAUSTION", "Avoid new entries when parabolic exhaustion context indicates late-stage blowoff risk."),
            ConfirmationSpecV2("C_DATA_QUALITY_CONFIRM", "Data/tape quality must be reliable enough to trust trigger and risk signals."),
            ConfirmationSpecV2("C_NO_TOPPING", "No topping-tail hard reversal signal on monitored structure timeframe."),
            ConfirmationSpecV2("C_VOLUME_BAR_DOMINANCE", "Rising red volume during pullback/consolidation is selling-pressure dominance and should pause/bail per setup."),
            ConfirmationSpecV2("VOLUME_CONFIRM", "Baseline volume confirmation must be present for breakouts/continuations."),
            ConfirmationSpecV2("K_VOLUME_CONFIRM", "Lightweight volume confirmation for fast-trigger eligibility; must not block first valid entry."),
            ConfirmationSpecV2("RELATIVE_VOLUME_CONFIRM", "Relative volume must confirm in-play attention."),
            ConfirmationSpecV2("SPREAD_CONFIRM", "Spread must remain within sanity bound for intended cadence."),
            ConfirmationSpecV2("LIQUIDITY_CONFIRM", "Liquidity prints must support execution feasibility."),
            ConfirmationSpecV2("LEVEL_HOLD", "Trigger level must hold after break/reclaim."),
            ConfirmationSpecV2("BREAK_AND_HOLD", "Break-and-hold confirmation required."),
            ConfirmationSpecV2("K_BREAK_AND_HOLD_CONFIRM", "Break-and-hold is optional for fast triggers and can tune sizing rather than entry eligibility."),
            ConfirmationSpecV2("RETEST_CONFIRM", "Retest must hold and reclaim to validate continuation."),
            ConfirmationSpecV2("NO_PARABOLIC_EXHAUSTION", "No parabolic exhaustion at entry moment."),
            ConfirmationSpecV2("DATA_QUALITY_CONFIRM", "Required fields must be present."),
        ),
    ),
    session_reference_law=SessionReferenceLawV2(
        pct_change_reference=(
            "Percent-change law: PRE/RTH/AH main gate references LAST_RTH_CLOSE; OVN/CLOSED/weekend uses persisted LAST_SESSION_REFERENCE context only. Open-relative movement must remain secondary telemetry."
        ),
        gap_reference=(
            "Gap law references session open versus prior close and is only meaningful around the open/RTH transition; it is not a generic CLOSED-session prep metric."
        ),
        closed_session_preparation_notes=(
            "During CLOSED preparation, persist prior valid pct/rvol/volume provenance for ranking and operator visibility; do not treat closed-session metrics as live RTH gating values."
        ),
    ),
    candle_and_volume_evidence=CandleAndVolumeEvidenceModelV2(
        evidence_tags=(
            "DOJI",
            "SHOOTING_STAR",
            "HAMMER",
            "LONG_UPPER_WICK",  # Ross terminology for long upper wick rejection; equivalent to TOPPING_TAIL / shooting-star warning.
            "MARUBOZU",
            "ENGULFING",
            "THREE_SOLDIERS_CROWS",
            "SPINNING_TOP",
            "TOPPING_TAIL",
            "CANDLE_OVER_CANDLE",
            "FIRST_NEW_HIGH",
            "VOLUME_CLIMAX",
            "STRONG_BULL_BODY",
            "STRONG_BEAR_BODY",
            "EXPANSION_CANDLE",
            "EXHAUSTION_WICK",
        ),
        volume_bar_dominance_law=(
            "Volume-bar dominance doctrine: rising red volume during pullback or consolidation indicates selling-pressure control; policy should pause adds and bail when reclaim/breakout thesis degrades."
        ),
        risk_exit_pause_semantics=(
            "DOJI implies indecision and reduced conviction, SHOOTING_STAR implies topping/rejection risk with pause-or-exit bias, and HAMMER implies reclaim potential only if follow-through confirms."
        ),
    ),
    momentum_weakness_and_exit=MomentumWeaknessAndExitLawV2(
        pullback_tiers=PullbackWeaknessTierModelV2(
            ideal_pullback_max=0.30,
            caution_pullback_max=0.40,
            hard_warning_pullback_max=0.50,
            behavior_by_tier=(
                "<=30% pullback is the strongest continuation tier when reclaim/volume confirm.",
                "30-40% pullback is still tradable but requires cleaner structure-hold behavior.",
                "40-50% pullback is caution territory: reduce aggression and tighten invalidation tolerance.",
                ">=50% pullback indicates weak momentum thesis; pause adds and bias toward bailout unless immediate reclaim proves otherwise.",
            ),
            intrabar_detection_notes=(
                "Weakness is detected on execution timeframes (10SEC in fast phases), and can trigger exits before the 1M candle closes."
            ),
            calibration_notes="Subject to empirical validation; 30/40/50 tiers are Ross-style calibration defaults.",
        ),
        volume_dominance=VolumeDominanceProxyModelV2(
            enable_proxy_thresholds=False,
            red_vs_green_volume_pause_ratio=1.0,
            red_vs_impulse_green_volume_bail_ratio=1.2,
            commentary=(
                "Red versus green volume bars are used as selling-pressure proxies: when red bars begin to dominate pullback/consolidation flow, "
                "continuation odds degrade and risk response should shift from add to protect/bail. "
                "Proxy ratios remain disabled by default to prevent false precision until calibrated."
            ),
            calibration_notes="Subject to empirical validation; proxy thresholds are doctrine knobs rather than fixed truths.",
        ),
        intrabar_exit_override=IntrabarExitOverrideLawV2(
            allowed_phases=("OPENING_DRIVE", "MORNING_MOMENTUM"),
            execution_timeframes=("10SEC",),
            doctrine=(
                "Breakout-or-bail doctrine: intrabar structure failure overrides candle-close confirmation authority in fast phases; "
                "the policy explicitly permits 10SEC exits before a 1M candle forms/closes to avoid hope-holding through reversals."
            ),
            override_examples=(
                "Breakout rejects and loses trigger level intrabar after initial push.",
                "Pullback exceeds hard-warning retrace tier while momentum stalls.",
                "Topping-tail rejection prints as red volume dominance expands.",
                "Key reclaim level (VWAP/EMA/PMH) fails intrabar before 1M confirmation.",
            ),
            calibration_notes="Subject to empirical validation; fast-phase override behavior should be validated with replay metrics.",
        ),
        candle_evidence_alignment_notes=(
            "Use CandleAndVolumeEvidenceModelV2 tags to contextualize weakness: DOJI = indecision, SHOOTING_STAR/long upper wick = rejection risk, "
            "HAMMER = potential reclaim only with follow-through confirmation."
        ),
        notes=(
            "Spec-only consolidation layer: codifies pullback weakness tiers, intrabar exit authority, and red-volume dominance proxies without runtime wiring changes. "
            "Gap/open behavior is judged at the open, while percent-change ranking remains a preparation-stage sorting signal."
        ),
    ),
    impulse_qualification=ImpulseQualificationAndMeasurementLawV2(
        structural_impulse_definition=(
            "Structural impulse is defined as the expansion leg from the last confirmed higher low to the most recent expansion high that has not yet been structurally invalidated."
        ),
        micro_impulse_definition=(
            "Micro impulse is defined as the breakout expansion from a trigger level (e.g., pullback high, ORB high, PMH) on execution timeframe (10SEC in fast phases)."
        ),
        retracement_calculation_basis=(
            "Retracement percentage is calculated as (impulse_high - current_price) / (impulse_high - impulse_low). Pullback tiers reference this structural range."
        ),
        entry_trigger_law=(
            "Primary micro-pullback entry: enter on first green candle that breaks the high of the previous red candle sequence during valid continuation context."
        ),
        stop_placement_law=(
            "Initial stop placement = low of pullback structure. Loss beyond pullback low invalidates continuation thesis."
        ),
        pullback_candle_structure_law=(
            "Red pullback candles should exhibit smaller bodies relative to the impulse green candle bodies. Expanding red bodies or long upper wicks degrade continuation probability."
        ),
        macd_preference_law=(
            "Prefer entries when MACD is positive or curling upward on structure timeframe (typically 1MIN; 5MIN for higher timeframe context). MACD is confirmation-weighted evidence, not universal gating."
        ),
        fifty_percent_reset_law=(
            "If retracement exceeds 50% of the structural impulse range, continuation thesis is considered weak. Bias shifts to bail-out and no re-entry until new structural impulse forms."
        ),
        timeframe_alignment_notes=(
            "Impulse and retracement are structure-based, not time-boxed. Evaluation is fractal across 5MIN, 1MIN, and 10SEC. Intrabar exit authority (10SEC) may trigger before 1MIN candle close."
        ),
        calibration_notes=(
            "30/40/50 pullback tiers reflect Ross-style empirical doctrine and require future replay/statistical validation."
        ),
        notes="Spec-only structural law. No runtime wiring or evaluator implementation in this PR.",
    ),
    structural_impulse_detection=StructuralImpulseDetectionModelV2(),


    structure_model=StructureModelV2(
        levels=(
            "HOD",
            "LOD",
            "PREMARKET_HIGH",
            "PREMARKET_LOW",
            "OPENING_RANGE_HIGH",
            "OPENING_RANGE_LOW",
            "VWAP",
            "EMA9",
            "EMA20",
            "PRIOR_DAY_HIGH",
            "PRIOR_DAY_LOW",
            "PRIOR_CLOSE",
            "MULTI_DAY_HIGH",
            "WHOLE_HALF_DOLLAR_LEVELS",
            "FLAG_HIGH_LOW",
            "PULLBACK_HIGH_LOW",
        ),
        zones=("BREAKOUT_LEVEL", "RECLAIM_ZONE", "CONSOLIDATION_RANGE", "IMPULSE_TO_PULLBACK_RETRACE_ZONE"),
        notes="Daily provides context; 5m validates setup; 1m/10s handle entry and risk monitoring.",
    ),
    position_management=PositionManagementV2(
        allow_scale_in=True,
        max_adds_per_position=3,
        allow_partials=True,
        averaging_down_allowed=False,
        notes=(
            "Adds are permitted only on fresh continuation structure (e.g., pullback re-entry). "
            "Scale-in adds use an explicit cap (3) in canonical law; broader risk-engine and portfolio caps still apply."
        ),
    ),
    trailing_model=TrailingModelV2(
        rules=(
            TrailingRuleV2("TRAIL_TO_PULLBACK_LOW", "After entry confirmation and first extension", "Trail under most recent pullback low/flag low."),
            TrailingRuleV2("TRAIL_TO_VWAP_EMA", "When continuation weakens or topping risk rises", "Tighten stop to VWAP/EMA9 structure."),
            TrailingRuleV2("TRAIL_ON_TOPPING_WARNING", "Upper-wick topping warning appears", "Pause adds and tighten stop aggressively."),
            TrailingRuleV2("TRAIL_POST_PARTIALS", "After partial profit taken", "Move stop toward break-even or structural higher-low as permitted."),
        )
    ),
    exit_model=ExitModelV2(
        rules=(
            ExitRuleV2("X_STRUCTURE_STOP", "Loss of pullback/flag/level structure", "Exit remaining position."),
            ExitRuleV2("X_VWAP_EMA_LOSS", "Loss of VWAP/EMA9 support shortly after setup", "Exit or de-risk immediately."),
            ExitRuleV2("X_FAILED_BREAKOUT", "Breakout fails and reclaims below trigger level", "Exit long and mark setup as failed."),
            ExitRuleV2("X_TOPPING_HALT", "Confirmed topping/reversal candle", "Halt new entries and flatten risk according to manager."),
            ExitRuleV2("X_TIME_SESSION", "Session closes or strategy enters CLOSED semantics", "No new entries; flatten open intraday risk per runtime risk controller."),
        )
    ),
    safety_model=SafetyModelV2(
        rules=(
            SafetyRuleV2("S_DATA_QUALITY", "Missing required market data fields", "Pause new entries until data requirements are restored."),
            SafetyRuleV2("S_SPREAD_LIQUIDITY", "Spread too wide or liquidity gate fails", "Reject candidate or pause symbol."),
            SafetyRuleV2("S_HALT_POLICY", "Volatility halt detected", "Disallow halt-chasing entries until resume structure confirms."),
            SafetyRuleV2("S_SSR_POLICY", "SSR active", "Allowed by selection policy but must be considered in execution feasibility checks."),
            SafetyRuleV2("S_CONSECUTIVE_LOSSES", "Max consecutive losses reached", "Stop trading (halt) for strategy cooling-off window."),
            SafetyRuleV2("S_CONNECTION_ISSUE", "Scanner/order connectivity degraded", "Emit non-trading diagnostics and block new executable intents."),
        )
    ),
    stock_selection_law=StockSelectionLawV2(
        price_model=PriceModelV2(
            min_price=1.0,
            max_price=20.0,
            preferred_upper_bound=10.0,
            reject_sub_dollar_rule=True,
            rationale_commentary=(
                "Ross momentum doctrine focuses on low-priced momentum names while avoiding sub-dollar instruments due to noise, "
                "manipulation risk, and poor execution quality. Preferred activity often clusters in the lower-price band even when "
                "the hard maximum extends higher."
            ),
            calibration_notes="Subject to empirical validation; current values reflect documented Ross doctrine.",
        ),
        gap_model=GapModelV2(
            hard_gap_threshold=10.0,
            soft_gap_threshold=7.0,
            percent_change_ranking_law="Higher percent change receives higher rank priority after hard-gate eligibility is satisfied.",
            gap_vs_pct_change_distinction=(
                "Gap threshold is an in-play eligibility gate, while percent change is a relative ranking accelerator among names "
                "already inside the tradable universe."
            ),
            calibration_notes="Subject to empirical validation; current values reflect documented Ross doctrine.",
        ),
        volume_model=VolumeModelV2(
            min_total_volume=1_000_000,
            min_premarket_volume=100_000,
            dollar_volume_min=5_000_000.0,
            liquidity_commentary=(
                "Total volume and premarket volume enforce baseline participation; dollar volume adds execution realism so nominal "
                "share prints do not mask thin liquidity."
            ),
            calibration_notes="Subject to empirical validation; current values reflect documented Ross doctrine.",
        ),
        relative_volume_model=RelativeVolumeModelV2(
            rvol_minimum=2.0,
            watchlist_rvol_min=0.5,
            focus_rvol_min=2.0,
            calibration_commentary=(
                "Discovery phase allows lower RVOL to observe emerging momentum candidates. "
                "Execution focus requires strong RVOL confirmation."
            ),
            calibration_notes=(
                "watchlist_rvol_min: Minimum RVOL required for a symbol to remain in WATCHLIST_K. "
                "focus_rvol_min: Minimum RVOL required for promotion from WATCHLIST_K to FOCUS_M."
            ),
        ),
        float_model=FloatModelV2(
            float_max_millions=20.0,
            float_preferred_zone="Preferred tier: low float names below roughly 10M shares often exhibit cleaner momentum responsiveness when other gates align.",
            float_explosive_zone="Ultra-low float explosive tier (roughly sub-5M) can produce the fastest expansions with elevated volatility-halt and slippage risk.",
            inverse_weighting_in_ranking=True,
            float_data_sources=("YAHOO", "FINVIZ", "NASDAQ"),
            ibkr_not_primary_reason=(
                "IBKR is not the primary float authority because float classifications can lag and may not capture rapid issuance "
                "updates with the consistency needed for premarket selection decisions."
            ),
            cache_policy_commentary=(
                "Float values should be cached with source attribution and refresh discipline to avoid stale single-source figures "
                "during fast-moving sessions."
            ),
            calibration_notes="Subject to empirical validation; current values reflect documented Ross doctrine.",
        ),
        catalyst_model=CatalystModelV2(
            require_catalyst=True,
            catalyst_quality_levels=("HIGH", "MEDIUM", "LOW", "UNCERTAIN"),
            internal_news_engine_primary=True,
            rss_fast_list_support=True,
            liquidity_proxy_when_uncertain=True,
            commentary=(
                "Catalyst is structural in Ross selection doctrine. Internal news intelligence is primary, RSS fast-list sources "
                "support speed, and when catalyst certainty is incomplete the policy demands stronger liquidity/price-action evidence "
                "rather than blind inclusion. Deliberate 27October2026 addition: confirmed regained/restored exchange-listing "
                "compliance is eligible only under the dedicated issuer-subject completed-event rule, verified original "
                "publisher provenance, original publication freshness, and existing uncertainty/dilution/ownership gates. "
                "Deficiency/delisting/appeal/extension/plan/conditional/negated or indirect decisions do not qualify; "
                "syndicated copies are not independent confirmation. No original-publisher verification authority is currently "
                "wired; retain diagnostic evidence and reject provenance-unverified. Feed availability, Google transport and "
                "publisher names cannot grant that authority. This adds eligibility, never automatic Focus/setup/intent."
            ),
        ),
    ),
    liquidity_sanity_model=LiquiditySanityModelV2(
        spread_max_pct=1.5,
        halt_policy="Active halts disallow fresh entries; resume participation only after post-halt structure and liquidity reconfirm.",
        ssr_handling="SSR is permitted but treated as an execution feasibility modifier requiring tighter confirmation.",
        execution_feasibility_commentary=(
            "Liquidity sanity enforces executable conditions so setup quality is not evaluated in isolation from spread/print behavior."
        ),
        calibration_notes="Subject to empirical validation; current values reflect documented Ross doctrine.",
    ),
    ranking_model=RankingModelV2(
        weight_pct_change=0.35,
        weight_rvol=0.30,
        weight_float_inverse=0.20,
        weight_catalyst=0.15,
        liquidity_penalty=0.25,
        ranking_commentary=(
            "Ranking prefers strongest session-aware percent-change momentum and RVOL, boosts lower-float responsiveness, incorporates catalyst "
            "quality, and penalizes weak tradability. Closed-session persisted metrics are prep context, not direct live execution authority."
        ),
        calibration_notes="Subject to empirical validation; current values reflect documented Ross doctrine.",
    ),
    data_requirements=DataRequirementsV2(
        required_fields=(
            "symbol",
            "session_label",
            "last_price",
            "pct_change",
            "volume",
            "rvol",
            "dollar_volume",
            "float_millions",
            "gate_checks",
            "candles_10s_1m_5m",
            "vwap",
            "ema9",
            "ema20",
            "premarket_high",
            "hod",
            "news_catalyst",
        ),
        optional_fields=(
            "bid",
            "ask",
            "spread_pct",
            "halted",
            "ssr",
            "macd",
            "l2_iceberg_signals",
            "session_open_price",
            "prior_close",
        ),
        notes="If required fields are absent, policy mandates pause/reject semantics rather than speculative execution. Session-reference and candle-evidence models are spec-only; optional fields use fallback behavior (e.g., MACD as non-blocking confirmation when unavailable).",
    ),
    premarket_preparation=PremarketPreparationModelV2(
        scan_focus=("GAPPERS", "TOP_PCT_GAINERS", "RELATIVE_VOLUME", "CATALYST_NEWS", "SYMpathy_SECTOR"),
        higher_timeframe_context=("DAILY", "WEEKLY"),
        required_levels=(
            PremarketLevelSpecV2("L_PREMARKET_HIGH", "Premarket high (PMH) — key breakout level and trigger context."),
            PremarketLevelSpecV2("L_PREMARKET_LOW", "Premarket low (PML) — risk boundary and failure context."),
            PremarketLevelSpecV2("L_PRIOR_CLOSE", "Prior close — gap reference anchor (session ref)."),
            PremarketLevelSpecV2("L_PRIOR_DAY_HIGH_LOW", "Prior day high/low — overhead supply and support zones."),
            PremarketLevelSpecV2("L_MULTI_DAY_LEVELS", "2–5 day highs/lows — breakout ceiling / room-to-run context."),
            PremarketLevelSpecV2("L_WHOLE_HALF_DOLLAR", "Whole/half dollar psych levels — common stall/break points."),
            PremarketLevelSpecV2("L_VWAP", "VWAP (intraday anchor) — reclaim/hold context."),
            PremarketLevelSpecV2("L_EMA9_EMA20", "EMA9/EMA20 (intraday trend) — pullback/continuation structure."),
            PremarketLevelSpecV2("L_EMA200_DAILY", "Daily EMA200 — major HTF resistance/support; room-to-run constraint."),
        ),
        required_filters=(
            PremarketFilterSpecV2(
                "F_CATALYST_REQUIRED",
                "A real catalyst must exist (news/earnings/sector move/upgrade). No catalyst => do not trade.",
                required=True,
            ),
            PremarketFilterSpecV2(
                "F_IN_PLAY_GAP_RVOL_FLOAT_PRICE",
                "Must satisfy Ross in-play gates: price range, gap%, RVOL, float ceiling, liquidity.",
                required=True,
            ),
            PremarketFilterSpecV2(
                "F_ROOM_TO_RUN_HTF",
                "Room-to-run must exist on DAILY/WEEKLY: avoid immediate overhead supply; ensure upside air above key levels.",
                required=True,
            ),
            PremarketFilterSpecV2(
                "F_EMA200_CONTEXT",
                "Check position vs DAILY EMA200: if below EMA200, require clear reclaim plan + room; if extended into EMA200, expect resistance/stalls.",
                required=True,
            ),
            PremarketFilterSpecV2(
                "F_OVERHEAD_SUPPLY_CHECK",
                "Identify overhead supply zones: prior day highs, multi-day highs, major moving averages, whole/half dollars.",
                required=True,
            ),
            PremarketFilterSpecV2(
                "F_SPREAD_LIQUIDITY_SANITY",
                "Premarket spread/liquidity sanity check: avoid symbols with unusable spread/prints.",
                required=True,
            ),
        ),
        optional_filters=(
            PremarketFilterSpecV2(
                "F_FLOAT_ROTATION",
                "Prefer low float momentum names; float rotation narrative can influence ranking.",
                required=False,
            ),
            PremarketFilterSpecV2(
                "F_SECTOR_SYMPATHY",
                "If sector/theme is moving (AI, EV, crypto miners), prefer sympathy names with clean levels.",
                required=False,
            ),
            PremarketFilterSpecV2(
                "F_ATR_RANGE_CONTEXT",
                "Daily ATR / typical range context: ensure realistic upside targets vs resistance.",
                required=False,
            ),
            PremarketFilterSpecV2(
                "F_NEWS_QUALITY",
                "Prefer high-quality catalysts (PR/SEC/major outlets) vs thin/rumour sources.",
                required=False,
            ),
        ),
        room_to_run_policy=(
            "Room-to-run means: from current price to next major resistance (multi-day high, prior day high, EMA200, whole dollar) "
            "there is sufficient distance to justify momentum continuation. If compressed into resistance, either skip or "
            "treat as scalp-only with reduced size/risk. EMA200 is treated as a major boundary: reclaiming it can be bullish; "
            "rejecting from it often stalls."
        ),
        notes=(
            "This model encodes Ross premarket due diligence: scan gappers/gainers, confirm catalyst, map HTF levels, "
            "validate room-to-run (incl EMA200), and only then proceed to intrabar execution (10SEC) during OPENING_DRIVE. This is spec-only; runtime wiring deferred."
        ),
    ),
    intrabar_execution=IntrabarExecutionModelV2(
        phase_specs=(
            IntrabarPhaseSpecV2(
                phase_id="PREMARKET_PREP",
                phase_name="Premarket Preparation",
                doctrine="Analyze DAILY/5M/1M context and prepare levels/watchlist only.",
                trading_intent_policy="No trading intents; preparation and gating only.",
            ),
            IntrabarPhaseSpecV2(
                phase_id="OPENING_DRIVE",
                phase_name="Opening Drive",
                doctrine="Aggressive momentum execution: structure from 5M+1M, entries/refinements on 10SEC with intrabar triggers.",
                trading_intent_policy="Micro-scalp rapid entry/exit loops are allowed when risk overlay and max consecutive losses constraints remain valid.",
            ),
            IntrabarPhaseSpecV2(
                phase_id="MORNING_MOMENTUM",
                phase_name="Morning Momentum",
                doctrine="Still aggressive after initial open; 10SEC execution remains permitted for continuation and reclaim triggers.",
                trading_intent_policy="Repeated attempts are allowed when setup quality and safety throttles remain green.",
            ),
            IntrabarPhaseSpecV2(
                phase_id="MIDDAY",
                phase_name="Midday",
                doctrine="Reduced aggression and lower cadence; prioritize cleaner confirmation over raw speed.",
                trading_intent_policy="Primary execution on 1M; 10SEC optional for precision-only entries/exits.",
            ),
            IntrabarPhaseSpecV2(
                phase_id="POWER_HOUR",
                phase_name="Power Hour",
                doctrine="Timeframe compression regime with slower cadence and stronger confirmation preference.",
                trading_intent_policy="5M plays the morning 1M role; 1M plays the morning 10SEC role.",
            ),
            IntrabarPhaseSpecV2(
                phase_id="LATE_DAY",
                phase_name="Late Day",
                doctrine="Timeframe compression continues into close; preserve selectivity and avoid overtrading.",
                trading_intent_policy="Execution cadence is slower than OPENING_DRIVE; prioritize high-quality continuation or reclaim only.",
            ),
            IntrabarPhaseSpecV2(
                phase_id="AFTER_HOURS",
                phase_name="After Hours",
                doctrine="If session semantics allow AH participation, trade conservatively with reduced cadence and higher safety constraints.",
                trading_intent_policy="Only allow intents that pass stricter liquidity/spread and operational safety checks.",
            ),
        ),
        timeframe_map=(
            IntrabarTimeframeMapV2(
                phase_id="PREMARKET_PREP",
                analysis_timeframes=("DAILY", "5MIN", "1MIN"),
                structure_timeframes=("DAILY", "5MIN", "1MIN"),
                execution_timeframes=(),
                candle_close_policy="Candle-close confirmation is for analysis only because this phase emits no trading intents.",
            ),
            IntrabarTimeframeMapV2(
                phase_id="OPENING_DRIVE",
                analysis_timeframes=("DAILY", "5MIN", "1MIN"),
                structure_timeframes=("5MIN", "1MIN"),
                execution_timeframes=("10SEC",),
                candle_close_policy="Do not require 1M candle close for Gap&Go/immediate momentum entries; intrabar 10SEC triggers are explicitly allowed.",
            ),
            IntrabarTimeframeMapV2(
                phase_id="MORNING_MOMENTUM",
                analysis_timeframes=("5MIN", "1MIN"),
                structure_timeframes=("5MIN", "1MIN"),
                execution_timeframes=("10SEC", "1MIN"),
                candle_close_policy="Intrabar trigger semantics remain valid on 10SEC; 1M close may be used when tape slows.",
            ),
            IntrabarTimeframeMapV2(
                phase_id="MIDDAY",
                analysis_timeframes=("5MIN", "1MIN"),
                structure_timeframes=("5MIN", "1MIN"),
                execution_timeframes=("1MIN", "10SEC"),
                candle_close_policy="Prefer candle-close confirmation on 1M for slower phases; use 10SEC only to refine price location.",
            ),
            IntrabarTimeframeMapV2(
                phase_id="POWER_HOUR",
                analysis_timeframes=("5MIN", "1MIN"),
                structure_timeframes=("5MIN", "1MIN"),
                execution_timeframes=("1MIN",),
                candle_close_policy="Timeframe compression: 5M carries the morning 1M structure role and 1M carries the morning 10SEC execution role.",
            ),
            IntrabarTimeframeMapV2(
                phase_id="LATE_DAY",
                analysis_timeframes=("5MIN", "1MIN"),
                structure_timeframes=("5MIN", "1MIN"),
                execution_timeframes=("1MIN",),
                candle_close_policy="Timeframe compression law remains in force; favor slower, confirmed executions and avoid OPENING_DRIVE cadence.",
            ),
            IntrabarTimeframeMapV2(
                phase_id="AFTER_HOURS",
                analysis_timeframes=("5MIN", "1MIN"),
                structure_timeframes=("5MIN", "1MIN"),
                execution_timeframes=("1MIN",),
                candle_close_policy="Conservative close-confirmation preference with strict spread/liquidity gating.",
            ),
        ),
        cadence_rules=(
            IntrabarCadenceRuleV2(
                rule_id="C_CONTROL_BUY_CONTROL_CLOSE",
                applies_to_phases=("OPENING_DRIVE", "MORNING_MOMENTUM"),
                doctrine="Control buy / control close doctrine: rapid entry/exit loops are allowed while risk overlay, stop discipline, and consecutive-loss guard remain active.",
            ),
            IntrabarCadenceRuleV2(
                rule_id="C_BURST_WINDOW",
                applies_to_phases=("OPENING_DRIVE",),
                doctrine="Burst trading is allowed during the first 15-60 minutes on 1-3 primary symbols; automation may concurrently manage up to focus_limit_m symbols under strict gating.",
            ),
            IntrabarCadenceRuleV2(
                rule_id="C_MIDDAY_SLOWDOWN",
                applies_to_phases=("MIDDAY", "POWER_HOUR", "LATE_DAY", "AFTER_HOURS"),
                doctrine="Cadence decelerates outside the morning drive: fewer attempts, stronger confirmation preference, and selective re-entry behavior.",
            ),
        ),
        symbol_rotation_law=SymbolRotationLawV2(
            doctrine="Trade the best 1-3 names, not everything; prioritize focus-list leaders while allowing automation to monitor multiple symbols with strict entry gating.",
            prioritization_rules=(
                "Prefer symbols already in focus list with strongest in-play alignment and clean structure.",
                "When several candidates qualify, allocate attention to the highest-quality momentum names first.",
            ),
            rotation_triggers=(
                "Rotate away when relative strength weakens, setup invalidates, or structure fails to reclaim/hold key levels.",
                "Rotate toward symbols showing cleaner continuation structure and execution feasibility.",
            ),
        ),
        safety_throttles=(
            IntrabarSafetyThrottleV2(
                throttle_id="T_SPREAD_LIQUIDITY_SANITY",
                trigger="Spread/liquidity sanity degrades for intended execution cadence.",
                behavior="Block micro-scalp rapid-fire intents until tradability returns to acceptable conditions.",
            ),
            IntrabarSafetyThrottleV2(
                throttle_id="T_HALT_INTERACTION",
                trigger="Halt risk, active halt, or unstable halt-resume tape during micro-scalp context.",
                behavior="Suspend rapid execution loops and require post-resume structure/liquidity validation before any continuation intent.",
            ),
            IntrabarSafetyThrottleV2(
                throttle_id="T_LATENCY_DEGRADATION",
                trigger="Connection/latency degradation detected for scanner, market data, or order path.",
                behavior="Block rapid-fire intents and degrade to non-trading diagnostics or slower confirmation-only behavior.",
            ),
            IntrabarSafetyThrottleV2(
                throttle_id="T_CANCEL_REPLACE_CHURN_GUARD",
                trigger="Cancel/replace churn indicates unstable quoting or excessive order management churn.",
                behavior="Apply churn guard to prevent hyperactive micro-scalp loops until execution stability is restored.",
            ),
        ),
        setup_family_relationship=(
            "Gap&Go, ORB, First Pullback, Bull Flag, ABCD, Momentum Reclaim, Premarket High Break, and related continuation families can all be executed via OPENING_DRIVE micro-scalp doctrine using 10SEC entries. "
            "Micro pullback is an execution tool used especially in the morning drive (not an afternoon-only concept); afternoon and late-day operation instead use timeframe compression and slower cadence."
        ),
        notes=(
            "Intrabar execution law is declarative and spec-only: it codifies phase-aware timeframe usage, candle-close rules, cadence, symbol rotation, and safety throttles without runtime wiring changes."
        ),
    ),
    notes=(
        "Spec-only full-law policy for P01 Ross Momentum. Gating is expected at scanner eligibility, "
        "pattern evaluation, and risk overlay stages; no runtime wiring changes are introduced here."
    ),
)

# Pattern cadence by phase:
# - RTH_OPEN => 1m structure / 10s trigger
# - RTH_MID => 3m structure / 30s trigger
# - RTH_LATE => 5m structure / 1m trigger

# RVOL law: scanner_rvol is discovery/focus gating metric; time_normalized_rvol is session-aware telemetry and contextual only.

# Float sourcing law: Float may be sourced from non-IBKR providers (Yahoo Finance, Finviz, optional Nasdaq fallback) with provenance and caching; cached external float is accepted authority when fresh under configured rules.

# Closed-session prep law: Closed/AH/OVN/weekend prep may persist ranking/context metrics and hydrate float/news/reference data for next session; prep metrics are context only, not live-RTH trigger authority.


# Legacy compatibility surface retained for existing scanner/orchestrator consumers.

class RossTradingMode(str, Enum):
    """Time-of-day / cadence presets.

    Ross trades the open aggressively with fast execution, and slows down later.
    We model this as *cadence presets* rather than different strategies.
    """

    OPENING_DRIVE = "OPENING_DRIVE"   # ~09:30-10:15 ET
    MIDDAY = "MIDDAY"                 # ~10:15-14:30 ET (typically reduced aggression)
    LATE_DAY = "LATE_DAY"             # ~14:30-16:00 ET (slower structure)


class UniverseSource(str, Enum):
    IBKR_TOP_GAINERS = "IBKR_TOP_GAINERS"
    CONFIG_SYMBOLS = "CONFIG_SYMBOLS"


@dataclass(frozen=True)
class UniverseSpec:
    source: UniverseSource = UniverseSource.IBKR_TOP_GAINERS
    ibkr_scan_code: str = "TOP_PERC_GAIN"
    top_n: Optional[int] = None
    region: Optional[str] = None
    instrument: Optional[str] = "STK"
    # Ross momentum authority uses broad US scanner coverage unless explicitly
    # overridden by policy. Adapter layers must not silently narrow this.
    location_code: Optional[str] = "STK.US"
    exchanges: Sequence[str] = ()


@dataclass(frozen=True)
class TimeframePlan:
    """Which timeframes are used for what, per mode."""

    bias_tf: str
    setup_tf: str
    structure_tf: str
    execution_tf: str


@dataclass(frozen=True)
class MicroPullbackSpec:
    """Legacy 2-3-red execution preference (execution timeframe).

    This retained preference is not the confirmed native detector's complete
    variant inventory. Native Micro supports 1-3 red/doji bars and the project's
    explicit single green lower-wick pause; see SetupFamilySpecV2 above.
    The separate armed-readiness API does not establish a confirmed entry.

    Core idea
    - Impulse leg up establishes momentum.
    - 2-3 small red candles pull back with "weak" selling.
    - Re-entry trigger: first green candle that breaks the high of the last red.

    The *impulse candle* used for normalization is mode-dependent:
    - OPENING_DRIVE: impulse is typically the 1-minute impulse leg.
    - LATE_DAY: impulse is typically the 5-minute impulse leg.
    """

    pullback_red_candles: Sequence[int] = (2, 3)

    # Body-size weakness (mechanical proxy for "small" red candles)
    # These are expressed as ratios of each red candle's body to the impulse body's size.
    max_each_red_body_to_impulse_body: float = 0.30

    # Total pullback depth (mechanical proxy for "controlled" pullback)
    # Expressed as pullback range vs impulse range (range = high-low).
    max_pullback_range_to_impulse_range: float = 0.50

    # Hold-above rules (setup/structure context)
    must_hold_above: Sequence[str] = ("VWAP", "EMA9", "EMA20")

    # Volume weakness (telemetry-first; threshold disabled by default)
    # If enabled, pause/reject when avg red volume is greater than
    # (red_volume_pause_ratio * impulse green volume).
    red_volume_pause_ratio: Optional[float] = None  # e.g., 0.40 .. 0.80 after calibration

    # Entry trigger
    # Enter when the first green candle after the red sequence breaks the last red high.
    require_break_last_red_high: bool = True


@dataclass(frozen=True)
class ToppingRiskSpec:
    """Top/reversal risk management.

    Ross repeatedly emphasises avoiding/recognising topping tails and reversals.

    Mechanical mapping:
    - PAUSE new entries when a candle shows a large upper wick relative to the body.
    - HALT new entries (and consider de-risking) when a *confirmed* reversal candle
      appears (e.g., clear shooting star / topping tail with failure).

    The exact "shooting star" definition varies by trader; this policy provides
    explicit ratios and keeps them configurable.
    """

    # Soft warning: upper wick >= 50% of body => pause new entries
    topping_wick_ratio_pause: float = 0.50

    # Hard warning: upper wick >= 100% of body AND candle closes red => halt new entries
    topping_wick_ratio_halt: float = 1.00

    # Timeframe where topping-risk is monitored (mode-dependent):
    # - OPENING_DRIVE: structure_tf (usually 1m)
    # - LATE_DAY: structure_tf (usually 5m) and execution_tf (1m)
    monitor_timeframes: Sequence[str] = ("STRUCTURE",)


@dataclass(frozen=True)
class IndicatorGates:
    """Indicator gates that Ross commonly references."""

    # MACD
    require_macd_positive_for_entries: bool = True

    # Optional: if MACD crosses against the position, treat as a warning/halt
    halt_on_macd_cross_against: bool = True


@dataclass(frozen=True)
class RiskAndPermissions:
    """Trade-permission controls.

    IMPORTANT
    - Ross does NOT publish a fixed "max trades per symbol". He may take many
      re-entries in a single name while it is in play.
    - Therefore: we do not hard-cap per-symbol trades here.

    Hard stops belong in the global risk engine / stop controller.
    """

    # Global safety (typical Ross rule of thumb: stop after 3 losses)
    max_consecutive_losses: int = 3

    # Strategy-specific guardrail (optional; default None means "no hard cap")
    max_trades_per_symbol: Optional[int] = None

    # Optional: max re-entries per symbol per *active move* (telemetry-first)
    max_reentries_per_symbol: Optional[int] = None


@dataclass(frozen=True)
class CapitalDeploymentConfig:
    """Capital deployment controls for Ross Momentum sizing."""

    use_full_available_funds: bool = True
    max_position_fraction_of_account: float = 1.0
    max_simultaneous_positions: int = 1
    capital_source: str = "AVAILABLE_FUNDS"
    override_generic_portfolio_caps: bool = True


@dataclass(frozen=True)
class RiskModelConfig:
    """Risk model settings that coexist with full-capital sizing support."""

    risk_per_trade_fraction: float = 0.01
    allow_full_capital_deployment: bool = True


@dataclass(frozen=True)
class RossMomentumPolicy:
    """Top-level policy used by the Orchestrator and Runner."""

    name: str = "ROSS_MOMENTUM"
    version: str = "v1"

    # Timeframe plans per mode
    timeframe_opening: TimeframePlan = TimeframePlan(
        bias_tf="DAILY",
        setup_tf="5MIN",
        structure_tf="1MIN",
        execution_tf="10SEC",
    )
    timeframe_midday: TimeframePlan = TimeframePlan(
        bias_tf="DAILY",
        setup_tf="5MIN",
        structure_tf="1MIN",
        execution_tf="10SEC",
    )
    timeframe_late_day: TimeframePlan = TimeframePlan(
        bias_tf="DAILY",
        setup_tf="15MIN",
        structure_tf="5MIN",
        execution_tf="1MIN",
    )

    range_break: RangeMeasurementSpec = RangeMeasurementSpec()
    ascending_triangle: TriangleMeasurementSpec = TriangleMeasurementSpec()
    pennant: PennantMeasurementSpec = PennantMeasurementSpec()
    micro_pullback: MicroPullbackSpec = MicroPullbackSpec()
    topping_risk: ToppingRiskSpec = ToppingRiskSpec()
    indicator_gates: IndicatorGates = IndicatorGates()
    risk: RiskAndPermissions = RiskAndPermissions()
    capital_deployment: CapitalDeploymentConfig = CapitalDeploymentConfig()
    risk_model: RiskModelConfig = RiskModelConfig()

    # Scanner/Universe policy belongs here; orchestrator imports it and passes it to scanner.
    stock_selection: "StockSelectionSpec" = field(
        default_factory=lambda: StockSelectionSpec()
    )

    # Level 2 / Tape reading (optional; can be disabled without subscriptions)
    # These are left as telemetry flags / hooks.
    level2_iceberg_detection_enabled: bool = False

    # Market hours assumptions
    market_open_time_et: str = "09:30"
    market_close_time_et: str = "16:00"

    # Temporary debug override for tracing Strategy → Intent → Execution blockers.
    debug_force_execution: bool = True


@dataclass(frozen=True)
class StockSelectionSpec:
    """Ross Momentum stock selection policy (Ross 5 pillars + tradability gates)."""

    policy_name: str = "ROSS_MOMENTUM"
    universe: UniverseSpec = field(default_factory=UniverseSpec)
    price_min: float = 1.0
    price_max: float = 20.0
    gap_min_pct: float = 10.0
    gap_max_pct: Optional[float] = None
    rvol_min: float = 2.0
    watchlist_rvol_min: float = 0.5
    focus_rvol_min: float = 2.0
    float_max_millions: float = 20.0
    liquidity_min_dollar_volume: Optional[float] = None
    min_volume: int = 1_000_000
    min_premarket_volume: int = 100_000
    premarket_volume_min: int = 100_000
    session_focus_volume_min: dict[str, int] = field(
        default_factory=lambda: {
            "RTH_OPEN": 250_000,
            "RTH_MID": 300_000,
            "RTH_LATE": 200_000,
            "AH": 150_000,
        }
    )
    spread_max_pct: Optional[float] = None
    require_catalyst: bool = True
    allow_halts: bool = False
    allow_ssr: bool = True
    data_quality_require_price: bool = True
    data_quality_require_bid_ask: bool = False
    watchlist_limit_k: int = 15
    focus_limit_m: int = 5
    top_gainers_n: int = 50
    max_symbols_per_cycle: int = 50
    session_allowlist: Sequence[str] = ("PRE", "RTH", "AH", "OVN")
    session_watchlist_rvol_min: dict[str, float] = field(
        default_factory=lambda: {
            "PRE": 0.5,
            "RTH_OPEN": 1.5,
            "RTH_MID": 1.0,
            "RTH_LATE": 0.8,
            "AH": 0.6,
            "CLOSED": 0.0,
            "WEEKEND": 0.0,
            "OVN": 0.4,
        }
    )
    session_focus_rvol_min: dict[str, float] = field(
        default_factory=lambda: {
            "PRE": 2.0,
            "RTH_OPEN": 2.5,
            "RTH_MID": 2.0,
            "RTH_LATE": 1.5,
            "AH": 1.25,
            "CLOSED": 999.0,
            "WEEKEND": 999.0,
            "OVN": 1.0,
        }
    )
    execution_permitted_sessions: Sequence[str] = ("PRE", "RTH_OPEN", "RTH_MID", "RTH_LATE")
    ranking_intent: str = "ROSS_MOMENTUM_STOCK_SELECTION"


def select_watchlist(
    observations: Sequence[CandidateMetrics],
    policy: RossMomentumPolicy | StockSelectionSpec | None = None,
) -> list[CandidateMetrics]:
    if policy is None:
        spec = RossMomentumPolicy().stock_selection
    elif hasattr(policy, "stock_selection"):
        spec = policy.stock_selection
    else:
        spec = policy
    session_allowlist = {
        normalize_session_label(session).upper() for session in spec.session_allowlist
    }
    eligible: list[CandidateMetrics] = []
    for observation in observations:
        reasons: list[str] = []
        raw_session_label = (observation.session_label or "").strip()
        session_label = normalize_session_label(raw_session_label).upper() if raw_session_label else ""
        if session_allowlist and session_label and session_label not in session_allowlist:
            reasons.append("SESSION_NOT_ALLOWED")
        gate_checks = observation.gate_checks or {}
        failed_gates = [name for name, passed in gate_checks.items() if not passed]
        if failed_gates:
            reasons.extend([f"GATE_FAIL:{name}" for name in failed_gates])
        if reasons:
            observation = replace(
                observation,
                drop_reasons=list({*observation.drop_reasons, *reasons}),
            )
        else:
            eligible.append(observation)
    ranked = sorted(
        eligible,
        key=lambda row: (
            row.rank_score or 0.0,
            row.pct_change or 0.0,
            row.dollar_volume or 0.0,
        ),
        reverse=True,
    )
    watchlist_limit = int(spec.watchlist_limit_k)
    if watchlist_limit <= 0:
        return []
    return ranked[:watchlist_limit]


RossStockSelectionPolicy = StockSelectionSpec



CANONICAL_POLICY = RossMomentumPolicy()
ROSS_POLICY = CANONICAL_POLICY


SESSION_PHASE_TO_MODE = {
    "PREMARKET": RossTradingMode.OPENING_DRIVE,
    "OPENING_0_30": RossTradingMode.OPENING_DRIVE,
    "MORNING": RossTradingMode.OPENING_DRIVE,
    "MIDDAY": RossTradingMode.MIDDAY,
    "LATE": RossTradingMode.LATE_DAY,
    "POWER_HOUR": RossTradingMode.LATE_DAY,
    "CLOSED": RossTradingMode.MIDDAY,
}


def timeframe_plan_for_mode(policy: RossMomentumPolicy, mode: RossTradingMode) -> TimeframePlan:
    if mode == RossTradingMode.OPENING_DRIVE:
        return policy.timeframe_opening
    if mode == RossTradingMode.LATE_DAY:
        return policy.timeframe_late_day
    return policy.timeframe_midday


def mode_for_session_phase(session_phase: str) -> RossTradingMode:
    return SESSION_PHASE_TO_MODE.get(session_phase, RossTradingMode.MIDDAY)


def timeframe_plan_for_session_phase(
    policy: RossMomentumPolicy,
    session_phase: str,
) -> TimeframePlan:
    return timeframe_plan_for_mode(policy, mode_for_session_phase(session_phase))


def stock_selection_policy_for_session_phase(
    policy: RossMomentumPolicy,
    session_phase: str,
) -> StockSelectionSpec:
    normalized = normalize_session_label(session_phase or "").upper()
    gap_min_pct = 5.0 if normalized == "PRE" else 10.0
    if normalized in {"PRE", "PREMARKET", "CLOSED"} and policy.stock_selection.top_gainers_n == 50:
        return replace(policy.stock_selection, top_gainers_n=150, gap_min_pct=gap_min_pct)
    return replace(policy.stock_selection, gap_min_pct=gap_min_pct)


# Session phase contract (authoritative): PRE, RTH_OPEN, RTH_MID, RTH_LATE, AH, OVN, CLOSED, WEEKEND.

# Pattern cadence by phase:
# - RTH_OPEN => 1m structure / 10s trigger
# - RTH_MID => 3m structure / 30s trigger
# - RTH_LATE => 5m structure / 1m trigger

# RVOL law: scanner_rvol is discovery/focus gating metric; time_normalized_rvol is session-aware telemetry and contextual only.

# Float sourcing law: Float may be sourced from non-IBKR providers (Yahoo Finance, Finviz, optional Nasdaq fallback) with provenance and caching; cached external float is accepted authority when fresh under configured rules.

# Closed-session prep law: Closed/AH/OVN/weekend prep may persist ranking/context metrics and hydrate float/news/reference data for next session; prep metrics are context only, not live-RTH trigger authority.


# Explicit project choice, approved 2026-10-07 for the Bull Flag/child
# Micro Pullback relationship. Not a default for other Ross setups.
BULL_FLAG_MICRO_MANAGEMENT_PROFILE = "BULL_FLAG_MICRO_2R_V1"


# NEW project policy adopted 8 November 2026, checkpoint bb703c41.
# Not historical Ross confirmation doctrine. Terminal accounted entry, reconciled
# owned truth and confirmed original selected protection are prerequisites.
# First QUALIFYING fresh completed bar on the retained execution/session plan
# closes STRICTLY below selected PMH. Its START must be >= the last accounted
# entry-fill timestamp; straddling/equality/wick/forming/stale/future/missing facts
# hold. An earlier above-PMH bar does not consume the rule. Phase/session changes
# are outside enrollment; no extra elapsed cutoff. Exit the confirmed owned
# remainder, with cached fills first and one bound native close identity.
# Original structural stop and TP=None retained. No 1R/2R/profit partials, trailing,
# adds/re-entry/time/session-flatten defaults or legacy PMH exit-plan activation.
PMH_COMPLETED_BAR_FAILURE_PROFILE = "PMH_COMPLETED_BAR_FAILURE_V1"


# NEW project policy adopted 9 November 2026 by explicit user instruction.
# Same post-terminal-fill completed-bar/owned-remainder safeguards as the bounded
# PMH subset, but each standalone occurrence uses its OWN measured entry anchor:
# flag high / first-pullback high / native micro-pause high. This failure threshold
# does not replace structural stop/invalidation. Observed phase/session/date change
# permanently expires enrollment. No elapsed cutoff, profit partial, target, trail,
# add/re-entry, time/session-flatten or generic-manager authority. Not Ross doctrine.
CENTRAL_STANDALONE_FAILURE_PROFILE = "CENTRAL_STANDALONE_COMPLETED_BAR_FAILURE_V1"
CENTRAL_STANDALONE_FAILURE_FAMILIES = frozenset({"BULL_FLAG", "FIRST_PULLBACK", "MICRO_PULLBACK"})


# NEW project policy adopted 9 November 2026, next breakout-group instruction.
# ONLY standalone native Key/Consolidation/Flat Top/ORB/HOD. The failure threshold
# is respectively selected key / measured range high / flat resistance / completed
# opening-range high / established RTH HOD. Original structural stop AND acceptance
# invalidation remain independent (notably Key). Same terminal-accounted-fill,
# healthy reconciled owned truth, original protection, retained completed-bar,
# strict close-below, post-fill START, no elapsed cutoff, permanent observed phase/
# session/date expiry, uncertainty/replay safeguards as the selected failure owner.
# No profit/partial/1R/2R/trail/add/reentry/timer/session-flatten/generic authority.
# PMH, central standalone and relationship2R scopes remain separate; not Ross doctrine.
BREAKOUT_STANDALONE_FAILURE_PROFILE = "BREAKOUT_STANDALONE_COMPLETED_BAR_FAILURE_V1"
BREAKOUT_STANDALONE_FAILURE_FAMILIES = frozenset({
    "KEY_LEVEL_BREAK", "CONSOLIDATION_BREAKOUT", "FLAT_TOP_BREAKOUT",
    "OPENING_RANGE_BREAKOUT", "HOD_BREAK",
})

# NEW project policy adopted 9 November 2026: recorded Alternative B for ONLY
# native standalone ABCD, canonical Momentum, Cup, Opening Drive, EMA/VWAP
# Pullbacks and Stair Step. Freeze each occurrence's selected canonical entry:
# B/trigger (not D), selected max(EMA9,VWAP) (not current indicators), own cup/
# drive/EMA/VWAP/stair trigger. Numeric regression witnesses are not policy levels.
# Preserve original structural stop AND acceptance invalidation, objectives/TPNone;
# Stair's stop and acceptance invalidation can differ. Same terminal full accounted
# entry/authoritative stamp/reconciled healthy owned truth/confirmed original
# protection, fresh COMPLETED retained timeframe/session bar START>=last fill,
# strict close below own frozen threshold, FULL confirmed owned remainder; earlier
# above/equal does not consume, no elapsed cutoff. Partial/ambiguous/missing/stale/
# future/forming/straddling facts hold. Observed phase/session/NY-date permanently
# expires even while gated. Fills first; stop/flat suppresses; same native identity,
# complete inventory/uncertainty/UNKNOWN/quarantine/no retry/replay remain mandatory.
# No profit/reduction percentages, targets, trailing, adds/re-entry or timers.
# Other profiles remain separate; this is NEW failed-entry policy, not Ross doctrine.
CANONICAL_STANDALONE_FAILURE_PROFILE = "CANONICAL_STANDALONE_COMPLETED_BAR_FAILURE_V1"
CANONICAL_STANDALONE_FAILURE_FAMILIES = frozenset({
    "ABCD", "VWAP_RECLAIM_CONTINUATION", "CUP_HANDLE", "OPENING_DRIVE",
    "EMA_PULLBACK", "VWAP_PULLBACK", "TREND_CONTINUATION_STAIR_STEP",
})

# Deliberate current decisions: direct GAP_GO stays entry-blocked without its
# own complete stop/acceptance contract; HALT_RESUME stays disabled without reliable
# authoritative halt/resumption facts. No inferred buffer/halts or acquisition.
# Five confidence vetoes retain the completed conservative scoring fallback.

def selected_completed_failure_profile(request):
    """Explicit applicability only; no generic family or target-model default."""
    if (request.get("relationship_context") or request.get("take_profit_price") is not None
            or request.get("target_model") == BULL_FLAG_MICRO_MANAGEMENT_PROFILE):
        return None
    family = request.get("setup_family_id")
    if family == "PREMARKET_HIGH_BREAK":
        return PMH_COMPLETED_BAR_FAILURE_PROFILE
    if isinstance(family, str) and family in CENTRAL_STANDALONE_FAILURE_FAMILIES:
        return CENTRAL_STANDALONE_FAILURE_PROFILE
    if isinstance(family, str) and family in BREAKOUT_STANDALONE_FAILURE_FAMILIES:
        return BREAKOUT_STANDALONE_FAILURE_PROFILE
    if isinstance(family, str) and family in CANONICAL_STANDALONE_FAILURE_FAMILIES:
        return CANONICAL_STANDALONE_FAILURE_PROFILE
    return None


# NEW delegated project policy, 9 November 2026. PAPER-only one-share full close,
# not historical Ross doctrine or a standalone transplant of relationship adds.
# Reuse the approved relationship's frozen actual E0 + 2*(E0-S0) template;
# require a completed retained-stream close AND fresh confirmed executable bid.
# Terminal full accounted entry/protection/healthy truth/session expiry/fills-first
# remain mandatory. No multi-share partial, cancelled-balance resumption, retry,
# trailing, add, target rewrite or operational enrollment is authorized here.
STANDALONE_ONE_SHARE_PROFIT_PROFILE = "STANDALONE_ONE_SHARE_2R_COMPLETED_CLOSE_V1"
STANDALONE_ONE_SHARE_PROFIT_FAMILIES = frozenset({
    "PREMARKET_HIGH_BREAK", "BULL_FLAG", "FIRST_PULLBACK", "MICRO_PULLBACK",
    "KEY_LEVEL_BREAK", "CONSOLIDATION_BREAKOUT", "FLAT_TOP_BREAKOUT",
    "OPENING_RANGE_BREAKOUT", "HOD_BREAK", "ABCD", "VWAP_RECLAIM_CONTINUATION",
    "CUP_HANDLE", "OPENING_DRIVE", "EMA_PULLBACK", "VWAP_PULLBACK",
    "TREND_CONTINUATION_STAIR_STEP",
})


def selected_one_share_profit_profile(request):
    family = request.get("setup_family_id")
    if (isinstance(family, str) and family in STANDALONE_ONE_SHARE_PROFIT_FAMILIES
            and selected_completed_failure_profile(request)):
        return STANDALONE_ONE_SHARE_PROFIT_PROFILE
    return None


def standalone_one_share_profit_basis(order, entry_fill_price):
    """Actual E0/original S0; historical name also serves explicitly enrolled units."""
    return _owned_terminal_profit_basis(order, entry_fill_price, selected_one_share_profit_profile)


def _owned_terminal_profit_basis(order, entry_fill_price, profile_owner):
    import math
    from collections.abc import Mapping
    from decimal import Context, Decimal, DecimalException, localcontext
    if not isinstance(order, Mapping):
        return None
    request = order.get("request", {})
    if not isinstance(request, Mapping):
        return None
    relationship = request.get("relationship_context")
    if relationship is not None and not isinstance(relationship, Mapping):
        return None
    try:
        profile = profile_owner(request)
    except (AttributeError, TypeError, ValueError):
        return None
    stop = request.get("stop_loss_price")
    if (not profile
            or type(order.get("filled")) is not int or type(order.get("requested")) is not int
            or not (order["filled"] == order["requested"] == 1
                or (selected_unit_management_profile(request) and order["filled"] == order["requested"] > 1))
            or order.get("terminal") is not True):
        return None
    try:
        if isinstance(entry_fill_price, bool) or isinstance(stop, bool):
            return None
        with localcontext(Context(prec=50)):
            if not math.isfinite(entry_fill_price) or not math.isfinite(stop):
                return None
            entry_decimal, stop_decimal = Decimal(str(entry_fill_price)), Decimal(str(stop))
            if not Decimal(0) < stop_decimal < entry_decimal:
                return None
            # Isolated Decimal input-price arithmetic preserves exact-cent
            # equality without inheriting caller traps, flags or precision.
            milestone_decimal = entry_decimal + 2 * (entry_decimal - stop_decimal)
            milestone = float(milestone_decimal)
            entry_as_float = float(entry_decimal)
        if not math.isfinite(milestone) or milestone <= entry_as_float:
            return None
        return entry_fill_price, stop, milestone
    except (TypeError, ValueError, OverflowError, DecimalException):
        return None


def standalone_profit_quote_evidence(quote, *, symbol, milestone, observed_at):
    return _standalone_exit_quote_evidence(quote, symbol=symbol, level=milestone,
        observed_at=observed_at, below=False)


def standalone_micro_cost_quote_evidence(quote, *, symbol, entry_price, observed_at):
    return _standalone_exit_quote_evidence(quote, symbol=symbol, level=entry_price,
        observed_at=observed_at, below=True)


def _standalone_exit_quote_evidence(quote, *, symbol, level, observed_at, below):
    """Existing snapshot facts/domain time owner, independently rechecked at dispatch."""
    import math
    from collections.abc import Mapping
    from src.domain.quote_freshness import quote_evidence, evidence_rejection
    read = quote.get if isinstance(quote, Mapping) else lambda key: getattr(quote, key, None)
    try:
        bid, ask = read("bid"), read("ask")
        evidence = quote_evidence(read("market_timestamp_utc"), read("timestamp_source"), read("data_quality_flags"))
        if (read("symbol") != symbol or read("source") != "IBKR"
                or not isinstance(read("data_quality_flags"), (tuple, list))
                or read("data_quality_flags")
                or read("snapshot_complete") is not True
                or read("market_data_type_confirmed") is not True
                or read("market_data_type") != "LIVE" or read("returned_market_data_type") != "LIVE"
                or evidence_rejection(evidence, now=observed_at)
                or isinstance(bid, bool) or isinstance(ask, bool)
                or not math.isfinite(bid) or not math.isfinite(ask)
                or not 0 < bid <= ask or (not bid < level if below else bid < level)):
            return None
        return {key: read(key) for key in ("symbol", "source", "snapshot_complete", "market_data_type_confirmed",
            "market_data_type", "returned_market_data_type", "bid", "ask")} | {
            "market_timestamp_utc": evidence["timestamp_utc"], "timestamp_source": evidence["timestamp_source"],
            "data_quality_flags": evidence["rejection_flags"]}
    except (TypeError, ValueError, OverflowError, AttributeError):
        return None


# NEW delegated synthetic-only project sizing policy (9 November 2026):
# ROSS_SYNTHETIC_REQUESTED_BASE_SIZE defaults to1.
# In-process TEST/PAPER/SMALL opt-in accepts integer base1..8, before the
# unchanged quality multiplier/whole-share rounding. This is a requested size,
# not a confidence uplift or a risk ceiling. Actual native output is retained;
# risk, capital, profile and execution may only clamp it. Relationships keep
# their existing producer/manager sizing. No multi-share profit enrollment is
# implied: the current single-stop owner lacks a partial/remainder contract.


# NEW delegated synthetic PAPER prerequisite, not Ross doctrine or partial policy.
# Explicit opt-in retains a distinct original-S0 STP native identity/total1 for
# each accounted owned unit. No cancellation/replacement/atomicity assumption.
# This initial-protection flag alone grants no discretionary management.
# Separate explicit synthetic unit-management enrollment is required below.
STANDALONE_UNIT_STOP_PROTECTION_PROFILE = "STANDALONE_UNIT_STOP_PROTECTION_V1"


def selected_unit_stop_profile(request):
    if request.get("selected_stop_units") is True and selected_one_share_profit_profile(request):
        return STANDALONE_UNIT_STOP_PROTECTION_PROFILE
    return None


# Bounded NEW project coordination policy (user-authorized), not Ross doctrine.
# Official same-session/client/order-ID modification contract:
# https://www.interactivebrokers.com/docs/tws-api/doc/orders/modify-order
# Type changes may reject; this is NOT an exchange-atomicity promise.
# https://interactivebrokers.github.io/tws-api/message_codes.html (104/105/329/2102)
# Existing unit total remains ONE, never the remaining quantity or a new SELL ID.
# MKT must be independently observed; uncertainty quarantines without retry.
# Untouched units require independently confirmed original-S0 stops. No cancel,
# replacement, generic OCA rebinding, trailing, break-even or add enrollment.
STANDALONE_UNIT_MANAGEMENT_PROFILE = "STANDALONE_UNIT_MANAGEMENT_V1"


def selected_unit_management_profile(request):
    if selected_relationship_unit_profit_profile(request):
        from src.config.config_resolver import get_ross_synthetic_relationship_unit_profit
        return RELATIONSHIP_UNIT_PROFIT_PROFILE if get_ross_synthetic_relationship_unit_profit() else None
    from src.config.config_resolver import get_ross_synthetic_unit_management
    if selected_unit_stop_profile(request) and get_ross_synthetic_unit_management():
        return STANDALONE_UNIT_MANAGEMENT_PROFILE
    return None


# NEW delegated project policy, 10 November 2026, synthetic standalone Micro only.
# Qualitative context (not the numerical/automation contract):
# https://www.warriortrading.com/pull-back-trading-strategy/
# https://media.warriortrading.com/2021/07/13171942/SAC-Micro-Pullback-Strategy-v2.pdf
# Keep the accepted once-half actual-2R partial. Only a fully accounted aggregate
# partial with POSITIVE gross realized proceeds above its frozen actual entry
# cost enrolls this rule. Fees/net profit and broker break-even are not promised.
# After its LAST authoritative accounted fill, a fresh completed retained-stream
# bar must START at/after that stamp and CLOSE strictly below frozen actual E0;
# a fresh confirmed executable bid must ALSO be strictly below E0. Equality,
# wick, forming/straddling/missing/stale/future facts HOLD. Existing family failure
# has priority; authoritative stop fills/flat suppress exits. Session/date expiry
# remains unchanged. No elapsed cutoff, price offset or new reward multiple.
# Close the confirmed owned remainder via existing unit identities and immutable
# final-write guards. Original S0 stays unchanged; no native BE/trail/add/retry.
STANDALONE_MICRO_COST_FAILURE_PROFILE = "STANDALONE_MICRO_POST_PARTIAL_COST_FAILURE_V1"


def selected_micro_cost_failure_profile(request):
    from src.config.config_resolver import get_ross_synthetic_micro_cost_failure
    if (request.get("setup_family_id") == "MICRO_PULLBACK"
            and selected_unit_management_profile(request)
            and get_ross_synthetic_micro_cost_failure()):
        return STANDALONE_MICRO_COST_FAILURE_PROFILE
    return None


def standalone_micro_cost_failure_basis(order, entry_fill_price):
    return _accounted_profitable_partial_basis(order, entry_fill_price, selected_micro_cost_failure_profile)


def _accounted_profitable_partial_basis(order, entry_fill_price, profile_selector):
    """Only existing accounting's sealed completed partial facts can enroll."""
    from decimal import Decimal, InvalidOperation
    from datetime import datetime
    request = order.get("request", {})
    action = order.get("unit_profit_exit") or {}
    basis = standalone_one_share_profit_basis(order, entry_fill_price)
    if (not profile_selector(request) or not basis
            or not order.get("protection_confirmed") or order.get("pmh_failure_exit")
            or order.get("quarantine") or order.get("cached_update_in_progress")
            or action.get("status") != "FILLED"
            or action.get("profile") != STANDALONE_ONE_SHARE_PROFIT_PROFILE
            or action.get("occurrence") != request.get("setup_metadata")
            or (action.get("entry_fill_price"), action.get("original_stop"), action.get("milestone")) != basis):
        return None
    try:
        qty, owned = action["reserved_quantity"], action["owned_quantity"]
        if not isinstance(action["accounted_fill_notional"], str):
            return None
        notional = Decimal(action["accounted_fill_notional"])
        stamp = action["last_accounted_fill_at"]
        if (type(qty) is not int or type(owned) is not int or not 0 < qty == owned // 2
                or not owned <= order["filled"] or qty != len(set(action["leg_ids"]))
                or type(action["accounted_fill_quantity"]) is not int or action["accounted_fill_quantity"] != qty
                or not notional.is_finite()
                or not notional > qty * Decimal(str(basis[0]))
                or datetime.fromisoformat(stamp).tzinfo is None):
            return None
        return basis[0], basis[1], stamp
    except (KeyError, TypeError, ValueError, OverflowError, InvalidOperation):
        return None


# NEW delegated project prerequisite, 10 November 2026. Separate synthetic
# TEST/PAPER/SMALL initial relationship base1..8/default1/env[]; existing quality
# and stricter caps remain. This is a REQUEST, never permission from a ceiling.
# Initial native filled quantity uses existing S0/accounting/reconciliation.
# NO native multi-share discretionary management is enrolled by this sizing:
# no add, re-entry, reduction, trailing or new failure exit until its native
# aggregate protection/sell-quantity coordination is proved. Protective fills
# still drain first. The durable veto follows original native requested size,
# even after stop partials reduce the remainder or config returns to default1.
# Approved one-share relationship and standalone policies remain separate.
def native_multi_relationship_initial(plan):
    if plan is None:
        return False
    original = plan.orders.get(plan.initial_order_id, {})
    version = original.get("owner_effect_version")
    requested = original.get("requested")
    request = original.get("request")
    request = request if isinstance(request, dict) else {}
    native_markers = (
        bool(original.get("unit_initial_protection_profile")),
        request.get("selected_stop_units") is True,
        original.get("unit_connection_epoch") is not None,
        original.get("unit_client_id") is not None,
    )
    exact_plain_one_share = (not any(native_markers)
        and type(version) is int and version == 1
        and type(requested) is int and requested == 1)
    if exact_plain_one_share:
        return False
    if not any(native_markers) and version is None:
        return False
    # Lift the multi/unknown-owner veto only for the exact retained one-share
    # native contract. Partial markers, cross-field drift and malformed values
    # remain fail-closed as unsupported ownership.
    context = request.get("relationship_context")
    context = context if isinstance(context, dict) else {}
    exact_retained_one_share = (
        type(version) is int and version == 1
        and type(requested) is int and requested == 1
        and original.get("unit_initial_protection_profile")
            == RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE
        and request.get("selected_stop_units") is True
        and type(request.get("quantity")) is int and request["quantity"] == 1
        and original.get("action") == context.get("action")
        and context.get("action") in {"ENTRY", "REENTRY"}
        and selected_relationship_unit_stop_profile(request)
            == RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE
        and type(original.get("unit_connection_epoch")) is int
        and type(original.get("unit_client_id")) is int
    )
    return not exact_retained_one_share


# Initial native multi-share relationships use the EXISTING total-one unit
# protection/lifecycle owner, persisted in their EXISTING plan.orders ledger.
# No aggregate-stop quantity amendment, extra ownership ledger or management
# enrollment is granted. Interrupted/restored/unknown units quarantine/no retry.
RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE = "RELATIONSHIP_UNIT_INITIAL_PROTECTION_V1"


def selected_relationship_unit_stop_profile(request):
    context = request.get("relationship_context") or {}
    if (request.get("selected_stop_units") is True and context.get("profile") == BULL_FLAG_MICRO_MANAGEMENT_PROFILE
            and (context.get("action") == "ENTRY"
                or (context.get("action") == "REENTRY" and request.get("quantity") == 1))
            and request.get("take_profit_price") is None):
        return RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE
    return None


# The ordinary Bull/Micro one-share 2R milestone keeps its existing TME
# trigger. This marker grants only same-ID coordination of the already-owned
# total-one protective STP; it does not enroll the completed-bar unit-profit
# policy used by multi-share relationships.
RELATIONSHIP_ONE_SHARE_2R_COORDINATION_PROFILE = "RELATIONSHIP_ONE_SHARE_2R_SAME_ID_V1"


def selected_relationship_one_share_2r_profile(request):
    if (selected_relationship_unit_stop_profile(request)
            and request.get("setup_family_id") == "BULL_FLAG"
            and request.get("target_model") == BULL_FLAG_MICRO_MANAGEMENT_PROFILE
            and type(request.get("quantity")) is int and request["quantity"] == 1):
        return RELATIONSHIP_ONE_SHARE_2R_COORDINATION_PROFILE
    return None


# Transport-only companion for the relationship manager's existing final-exit
# decisions. It grants no new exit trigger or price rule: once the manager has
# independently selected a full close, the already-working total-one protective
# identity is converted in place instead of submitting an overlapping SELL.
RELATIONSHIP_ONE_SHARE_FINAL_PROFILE = "RELATIONSHIP_ONE_SHARE_FINAL_SAME_ID_V1"
RELATIONSHIP_ONE_SHARE_EXIT_COORDINATION_PROFILE = RELATIONSHIP_ONE_SHARE_FINAL_PROFILE
RELATIONSHIP_ONE_SHARE_EXIT_REASONS = frozenset({
    "STOP_LOSS_HIT", "STOP_LOSS_BREAK", "TARGET_HIT",
    "NO_IMMEDIATE_FOLLOW_THROUGH", "STALL_AT_LEVEL", "MOMENTUM_WEAKNESS",
    "VOLUME_REVERSAL", "MACD_INVALID", "TRAILING_STOP_BROKEN",
    "MAX_HOLD_TIME_EXCEEDED", "TIME_STOP",
})


def selected_relationship_one_share_exit_profile(request):
    if selected_relationship_one_share_2r_profile(request):
        return RELATIONSHIP_ONE_SHARE_EXIT_COORDINATION_PROFILE
    return None


def native_multi_relationship_action_veto(manager, context):
    """Retain initial-only scope across the genuine fresh-ID REENTRY shape."""
    plans = getattr(manager, "_relationship_plans", {})
    if native_multi_relationship_initial(plans.get(context.get("relationship_id"))):
        return True
    return bool(context.get("action") == "REENTRY" and context.get("security_id") and context.get("parent_id")
        and any(plan.security_id == context["security_id"] and plan.parent_id == context["parent_id"]
            and native_multi_relationship_initial(plan) for plan in plans.values()))


# NEW delegated project automation, 10 November 2026; not Ross quotations or
# standalone policy enrollment. Existing Bull/Micro relationship's once floor-half
# actual E0+2R milestone (TME._relationship_milestone) gains a separate synthetic
# unit coordinator ONLY. Require terminal accounted/reconciled entry, independently
# confirmed original S0 protection and healthy owned truth. First fresh completed
# retained-stream bar START>=last accounted entry fill must close>=E0+2*(E0-S0),
# plus fresh confirmed executable bid>=that frozen milestone. Same original
# phase/date only. Reserve floor(current confirmed ownedQ/2) untouched total-one
# IDs ONCE and convert only those same IDs; untouched remainder original stops
# independently confirmed. Pending market units are not certified stop-protected.
# No generic TME defaults, new failure, cost/break-even/trailing, add/re-entry,
# cancelled-unit replacement/resumption or broker atomicity guarantee is adopted.
# Numeric TP remains None; standalone enrollment cannot authorize this policy.
RELATIONSHIP_UNIT_PROFIT_PROFILE = "RELATIONSHIP_UNIT_2R_COMPLETED_CLOSE_V1"


def selected_relationship_unit_profit_profile(request):
    if (selected_relationship_unit_stop_profile(request)
            and request.get("setup_family_id") == "BULL_FLAG"
            and request.get("target_model") == BULL_FLAG_MICRO_MANAGEMENT_PROFILE
            and type(request.get("quantity")) is int and 1 < request["quantity"] <= 8):
        return RELATIONSHIP_UNIT_PROFIT_PROFILE
    return None


def selected_owned_profit_profile(request):
    return selected_relationship_unit_profit_profile(request) or selected_one_share_profit_profile(request)


def owned_selected_profit_basis(order, entry_fill_price):
    return _owned_terminal_profit_basis(order, entry_fill_price, selected_owned_profit_profile)


# NEW delegated project automation policy, 10 November 2026; not historical Ross
# confirmation doctrine. Qualitative partial -> entry-price protection guidance:
# https://www.warriortrading.com/pull-back-trading-strategy/
# The existing Micro PDF supports measured original pullback-low protection.
# Keep accepted once-half actual-2R partial and PR1207 cost-failure priority.
# ONLY terminal accounted GROSS-profitable partial + reconciled protected owned
# remainder can qualify. First fresh COMPLETED retained 10s/1m bar starting at
# or after LAST accounted partial fill must close STRICTLY ABOVE frozen E0.
# Existing family/cost failure has priority. Require fresh confirmed executable
# bid AND bar close strictly above the smallest qualified-grid ceiling of E0.
# Never loosen already tighter protection. Existing freshness and retained
# session/date expiry apply; no new elapsed cutoff, buffer, target or multiplier.
# One durable root attempt for all remaining total-one STP identities. Mixed
# observed outcomes quarantine irreversibly, no compensating write/retry. Fills
# still drain through existing accounting; no new discretionary actions during
# uncertainty. After confirmed tightening PR1207 cost failure remains enrolled.
# E0 is GROSS actual entry, NOT fee-adjusted break-even; original S0 remains risk
# basis, invalidation and TP=None unchanged. Matching inventory is observed-price
# evidence ONLY, not native revision/atomicity/continuous protection certainty.
# Separate TEST/PAPER/SMALL in-process default-off enrollment; standalone only.
STANDALONE_MICRO_COST_TIGHTENING_PROFILE = "STANDALONE_MICRO_POST_PARTIAL_COST_TIGHTENING_V1"


def selected_micro_cost_tightening_profile(request):
    from src.config.config_resolver import get_ross_synthetic_micro_cost_tightening
    if (not request.get("relationship_context") and selected_micro_cost_failure_profile(request)
            and get_ross_synthetic_micro_cost_tightening()):
        return STANDALONE_MICRO_COST_TIGHTENING_PROFILE
    return None


def standalone_micro_tightening_basis(order, entry_fill_price):
    if not selected_micro_cost_tightening_profile(order.get("request", {})) or order.get("stop_price_revision"):
        return None
    return standalone_micro_cost_failure_basis(order, entry_fill_price)


# NEW delegated project automation policy, 11 November 2026, standalone Bull.
# Primary guidance: Ross Cameron, "Bull Flag Chart Pattern & Trading Strategies",
# displayed update 22 October 2023, coordinator retrieval 11 November 2026:
# https://www.warriortrading.com/bull-flag-trading/
# "When to Take Exit a Trade in a Bull Flag Pattern" describes taking half at
# the first target and moving the remainder stop to entry. It does NOT specify
# these automation choices: retain accepted floor-half actual-2R partial; require
# terminal accounted GROSS profit and independently reconciled/protected owned
# remainder; first fresh COMPLETED retained 10s/1m bar START at/after LAST partial
# fill, CLOSE strictly ABOVE frozen E0, executable confirmed bid also above the
# qualified decimal-grid E0 ceiling; bar close must also exceed that ceiling.
# Existing freshness/session/date expiry,
# structural-failure priority, one durable all-unit same-ID/TOTAL1 attempt,
# immutable final-write authority and irreversible mixed-outcome quarantine apply.
# Never loosen/cross the market. Original S0 stays risk/milestone basis, separate
# invalidation and TP=None remain. No Micro cost-failure exit is adopted for Bull.
# Entry cost is gross, not fees/guaranteed break-even; observed price is not native
# revision identity/atomicity/continuous protection. Default-off TEST/PAPER/SMALL
# only; no relationship, trailing, adds, operational enrollment or resumption.
STANDALONE_BULL_COST_TIGHTENING_PROFILE = "STANDALONE_BULL_POST_PARTIAL_COST_TIGHTENING_V1"


def selected_bull_cost_tightening_profile(request):
    from src.config.config_resolver import get_ross_synthetic_bull_cost_tightening
    if (request.get("setup_family_id") == "BULL_FLAG" and not request.get("relationship_context")
            and selected_unit_management_profile(request) and get_ross_synthetic_bull_cost_tightening()):
        return STANDALONE_BULL_COST_TIGHTENING_PROFILE
    return None


# NEW project policy adopted 12 November 2026 by explicit user instruction;
# not a Ross quotation. The confirmed post-PROJECT2R-partial standalone First
# Pullback remainder retains its OWN measured pullback-low S0. Existing family
# failure, frozen E0/S0/invalidation/objective, TP=None and truth/uncertainty gates
# remain authoritative. No entry-cost stop, cost-failure exit, trail, add or
# resumption is adopted. Applicability below does not certify a partial or owned
# protection; existing accounting/lifecycle owners establish those facts. Reuse
# existing synthetic unit-management enrollment and quantity/cap owners.
STANDALONE_FIRST_ORIGINAL_STOP_RETENTION_PROFILE = "STANDALONE_FIRST_POST_PARTIAL_ORIGINAL_STOP_RETENTION_V1"


def selected_first_original_stop_retention_profile(request):
    if (request.get("setup_family_id") == "FIRST_PULLBACK" and not request.get("relationship_context")
            and selected_unit_management_profile(request)):
        return STANDALONE_FIRST_ORIGINAL_STOP_RETENTION_PROFILE
    return None


def selected_cost_tightening_profile(request):
    if selected_first_original_stop_retention_profile(request):
        return None
    return selected_micro_cost_tightening_profile(request) or selected_bull_cost_tightening_profile(request)


def standalone_cost_tightening_basis(order, entry_fill_price):
    if order.get("stop_price_revision"):
        return None
    return _accounted_profitable_partial_basis(order, entry_fill_price, selected_cost_tightening_profile)
