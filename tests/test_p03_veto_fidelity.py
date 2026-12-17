"""Causal real-policy/adapter/runner controls, synthetic external facts only."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.domain.market_snapshot import MarketSnapshot
from src.domain.quote_freshness import quote_evidence
from src.strategies.mean_reversion.adapters import (
    build_scanner_facts, build_market_regime_facts,
    policy_decision_to_model_intent,
)
from src.strategies.mean_reversion.mean_reversion_strategy_policy import (
    MeanReversionStrategyPolicy, MeanReversionPolicyConfig, MarketRegimeFacts,
)
from src.strategy.strategy_runner import StrategyRunner
from src.utils.time_utils import market_session_phase
from src.strategies.mean_reversion.tests.test_verify_patch_determinism import _candidate

NOW = datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def config(monkeypatch):
    for name in ("FORCE_SESSION", "SESSION_OVERRIDE", "MARKET_SESSION_OVERRIDE", "FORCE_EXECUTION_WINDOW"):
        monkeypatch.delenv(name, raising=False)
    set_config_overrides({"RUN_MODE": "SIM", "SESSION_PHASE_OVERRIDE": "",
                          "MARKET_HOLIDAYS": set(), "MARKET_HALF_DAYS": set()})
    yield
    set_config_overrides(None)


def candidate(**changes):
    data = dict(vars(_candidate("MRV")))
    data.update(last_price=110., bid=109.99, ask=110.01, vwap=100., ema9=100.,
                ema20=100., atr=5., rejection_wick_up_flag=True,
                failed_breakout_up_flag=True, quote_evidence=quote_evidence(NOW, "LAST_TRADE"))
    data.update(changes)
    # Retain only coherently supplied spread for default quote facts.
    if "spread" not in changes:
        data["spread"] = 0.02
    return SimpleNamespace(**data)


def facts(row=None, snapshot=None, now=NOW, label="RTH"):
    return build_scanner_facts(row or candidate(), snapshot,
                              timestamp_utc=now.isoformat(), session_label=label)


def calm():
    # Explicit synthetic external facts, not inferred from one aggregate label.
    return MarketRegimeFacts(spy_trending_up=False, spy_trending_down=False,
                             qqq_trending_up=False, qqq_trending_down=False,
                             major_macro_event_window=False)


def decision(value=None, regime=None):
    return MeanReversionStrategyPolicy(MeanReversionPolicyConfig()).evaluate_symbol(
        value or facts(), regime or calm())


def test_genuine_complete_policy_approval_and_mapping_retains_own_contract():
    measured = facts()
    approved = decision(measured)
    assert approved.allowed and approved.reason == "APPROVED"
    assert approved.setup == "FAILED_BREAKOUT_REVERSION"
    intent = policy_decision_to_model_intent(approved, facts=measured,
        strategy_name="MeanReversionStrategy", trader_type="QUANT")
    assert intent.direction == "SHORT"
    assert intent.stop_loss_price == 110.75
    assert intent.take_profit_price == 100.5
    assert intent.invalidation_level == approved.intent.stop_price
    assert intent.pattern_name == approved.setup
    assert 0 < intent.confidence <= 1
    assert not intent.synthetic


@pytest.mark.parametrize("value", [True, [], {}, "duck"])
def test_runner_rejects_non_snapshot_without_consuming_valid_row(value, capsys):
    set_config_overrides({"SELECTED_STRATEGY": "mean_reversion", "RUN_MODE": "SIM",
        "MEAN_REVERSION_STRATEGY_ENABLED": True, "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "SCANNER_DATA_SOURCE": "IBKR", "LIVE_EXECUTION_PROBE_MODE": False})
    if value == "duck":
        value = SimpleNamespace(**vars(MarketSnapshot(symbol="BAD", bid=109.99, ask=110.01, last=110.,
            asof_utc=NOW, market_timestamp_utc=NOW, timestamp_source="LAST_TRADE")))
    invalid = facts(candidate(symbol="BAD"), snapshot=value)
    assert invalid.source_fact_errors == ("INVALID_SNAPSHOT",)
    assert invalid.last == 0.0 and not invalid.quote_time_valid
    intents = StrategyRunner().process(
        strategy_key="mean_reversion", watchlist=[candidate(symbol="BAD"), candidate(symbol="GOOD")],
        snapshots={"BAD": value}, session_label="RTH", timestamp_utc=NOW.isoformat(),
        mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert intents == []
    output = capsys.readouterr().out
    assert "symbol=BAD decision=SKIP reason=INVALID_PRICE_OR_SYMBOL" in output
    assert "symbol=GOOD decision=SKIP reason=MACRO_EVENT_STATE_UNKNOWN" in output


def long_candidate(**changes):
    values = dict(last_price=90., bid=89.99, ask=90.01, rejection_wick_up_flag=False,
                  failed_breakout_up_flag=False, rejection_wick_down_flag=True)
    values.update(changes)
    return candidate(**values)


@pytest.mark.parametrize(("primary_mean", "family", "mean_price"), [
    ("VWAP", "VWAP_EXTENSION_SNAPBACK", 100.0),
    ("EMA9", "EMA_STRETCH_REVERSION", 99.0),
    ("EMA20", "EMA_STRETCH_REVERSION", 101.0),
])
@pytest.mark.parametrize(("make_row", "side", "cushion"), [
    (long_candidate, "LONG", -0.5),
    (candidate, "SHORT", 0.5),
])
def test_named_snapback_uses_selected_mean_and_preserves_side(
    primary_mean, family, mean_price, make_row, side, cushion,
):
    measured = facts(make_row(
        vwap=100.0, ema9=99.0, ema20=101.0,
        failed_breakout_down_flag=False, failed_breakout_up_flag=False,
    ))
    policy = MeanReversionStrategyPolicy(MeanReversionPolicyConfig(primary_mean=primary_mean))
    result = policy.evaluate_symbol(measured, calm())

    assert result.allowed and result.setup == family
    assert result.intent.entry_type.value == "LIMIT"
    mapped = policy_decision_to_model_intent(
        result, facts=measured, strategy_name="MeanReversionStrategy", trader_type="QUANT",
    )
    assert mapped.direction == side
    assert mapped.pattern_name == family
    assert mapped.take_profit_price == pytest.approx(mean_price + cushion)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("wick_aligned", [False, True])
def test_exhaustion_spike_setup_requires_side_aligned_wick(side, wick_aligned):
    make_row = long_candidate if side == "LONG" else candidate
    measured = facts(make_row(
        volume_deceleration_flag=True,
        failed_breakout_down_flag=side == "LONG",
        failed_breakout_up_flag=side == "SHORT",
        rejection_wick_down_flag=wick_aligned == (side == "LONG"),
        rejection_wick_up_flag=wick_aligned == (side == "SHORT"),
    ))
    configured = MeanReversionStrategyPolicy(MeanReversionPolicyConfig(
        enable_failed_breakout_reversion=False,
        enable_vwap_extension_snapback=False,
    ))

    result = configured.evaluate_symbol(measured, calm())

    if not wick_aligned:
        assert not result.allowed and result.intent is None
        assert result.reason == "NO_MATCHING_ENABLED_SETUP"
        return
    assert result.allowed and result.intent.side.value == side
    expected = "EXHAUSTION_SPIKE_TIME_REVERSION"
    mapped = policy_decision_to_model_intent(
        result, facts=measured, strategy_name="MeanReversionStrategy", trader_type="QUANT",
    )
    assert mapped.pattern_name == expected


@pytest.mark.parametrize(("high", "low", "admitted"), [
    (None, 89.50, False),
    (90.20, None, False),
    (90.20, 89.50, True),
])
def test_p03_range_required_stop_uses_known_range(high, low, admitted):
    policy = MeanReversionStrategyPolicy(MeanReversionPolicyConfig(require_hod_lod=True))
    result = policy.evaluate_symbol(facts(long_candidate(hod=high, lod=low)), calm())
    assert result.allowed is admitted
    if admitted:
        assert result.intent.stop_price == pytest.approx(low - .75)
    else:
        assert result.reason == "SESSION_RANGE_REQUIRED"


def test_complete_long_limit_policy_preserves_trade_geometry():
    measured = facts(long_candidate())
    approved = decision(measured)
    assert approved.allowed and approved.intent is not None
    assert approved.intent.entry_type.value == "LIMIT"
    assert approved.intent.entry_price == pytest.approx(89.75)
    assert approved.intent.stop_price == pytest.approx(89.25)
    assert approved.intent.target_price == pytest.approx(99.5)
    assert approved.diagnostics["rr"] == pytest.approx(19.5)


@pytest.mark.parametrize("row", [candidate(hod=109.), candidate(hod=109.25),
    long_candidate(lod=90.6), long_candidate(lod=90.5)],
    ids=["short-beyond-stop", "short-at-stop", "long-beyond-stop", "long-at-stop"])
def test_reversion_rejects_candidate_whose_protective_stop_is_at_or_across_entry(row):
    measured = facts(row)
    refused = decision(measured)
    assert refused.reason == "INVALID_STOP_PRICE"
    assert not refused.allowed and refused.intent is None
    assert policy_decision_to_model_intent(refused, facts=measured,
        strategy_name="MeanReversionStrategy", trader_type="QUANT") is None


@pytest.mark.parametrize("row", [candidate(), long_candidate()], ids=["short-market", "long-limit"])
def test_reversion_rejects_target_pushed_past_entry_by_configured_cushion(row):
    measured = facts(row)
    cfg = MeanReversionPolicyConfig(target_cushion_atr=3.0)
    refused = MeanReversionStrategyPolicy(cfg).evaluate_symbol(measured, calm())
    assert refused.reason == "INVALID_TARGET_PRICE"
    assert not refused.allowed and refused.intent is None


@pytest.mark.parametrize("mode", [RunMode.SIM, RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_all_policy_vetoes_stay_empty_through_actual_runner(mode, monkeypatch, capsys):
    set_config_overrides({"SELECTED_STRATEGY": "mean_reversion", "RUN_MODE": mode.value,
        "MEAN_REVERSION_STRATEGY_ENABLED": True, "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "SCANNER_DATA_SOURCE": "MOCK", "ROSS_VALIDATION_OVERRIDE_ENABLED": True,
        "LIVE_EXECUTION_PROBE_MODE": False})
    monkeypatch.setenv("FORCE_EXECUTION_WINDOW", "1")
    runner = StrategyRunner()
    # Real CandidateMetrics; a dict lacking attributes would never evaluate.
    row = replace(_candidate("VETO"), halted=True)
    result = runner.process(strategy_key="mean_reversion", watchlist=[row], snapshots={},
        session_label="RTH", timestamp_utc=NOW.isoformat(), mode=mode, session_phase="RTH_MID")
    assert result == []
    out = capsys.readouterr().out
    assert "symbol=VETO decision=SKIP" in out and "considered=1 signals=0" in out
    assert "MEAN_REVERSION_FALLBACK" not in out and "[ROSS][FORCED_INTENT]" not in out


@pytest.mark.parametrize("label,stamp,minutes", [
    ("RTH_OPEN", "2026-11-13T14:35:00+00:00", 5),
    ("RTH_MID", "2026-11-13T16:30:00+00:00", 120),
    ("RTH_LATE", "2026-11-13T20:30:00+00:00", 360),
    ("RTH", "2026-11-13T16:30:00+00:00", 120),
    ("REG", "2026-11-13T20:30:00+00:00", 360),
])
def test_actual_rth_phase_and_coarse_aliases(label, stamp, minutes):
    measured = build_scanner_facts(candidate(), None, timestamp_utc=stamp, session_label=label)
    assert measured.is_rth is True and measured.minutes_since_open == minutes


@pytest.mark.parametrize("label,stamp", [
    ("RTH_MID", "2026-11-14T16:30:00+00:00"), # weekend
    ("RTH", "2026-11-13T22:00:00+00:00"), # after actualclose
    ("RTH", "2026-11-13T13:00:00+00:00"), # premarket
    ("UNKNOWN", "2026-11-13T16:30:00+00:00"),
    ("CLOSED", "2026-11-13T16:30:00+00:00"),
    ("RTH_OPEN", "2026-11-13T16:30:00+00:00"), # phaseconflict
    ("RTH", "2026-11-13T16:30:00"), # timezoneunknown
    ("RTH", "malformed"),
])
def test_label_cannot_manufacture_session_eligibility(label, stamp):
    measured = build_scanner_facts(candidate(), None, timestamp_utc=stamp, session_label=label)
    assert measured.is_rth is False and measured.minutes_since_open is None
    assert not decision(measured).allowed


@pytest.mark.parametrize("key", ["FORCE_SESSION", "SESSION_OVERRIDE", "MARKET_SESSION_OVERRIDE"])
def test_env_override_cannot_grant_session(key, monkeypatch):
    monkeypatch.setenv(key, "RTH")
    assert not facts().is_rth


def test_config_override_holiday_and_halfday_cannot_grant_session():
    set_config_overrides({"SESSION_PHASE_OVERRIDE": "RTH_MID"})
    assert not facts().is_rth
    set_config_overrides({"MARKET_HOLIDAYS": {NOW.date()}})
    assert not facts().is_rth
    set_config_overrides({"MARKET_HALF_DAYS": {NOW.date()}})
    assert not facts(now=NOW.replace(hour=19)).is_rth


@pytest.mark.parametrize("minutes,allowed,reason", [(4, False, "TOO_EARLY_AFTER_OPEN"),
    (5, True, "APPROVED"), (360, True, "APPROVED"), (361, False, "TOO_LATE_IN_SESSION")])
def test_existing_inclusive_time_boundaries(minutes, allowed, reason):
    observed = replace(facts(), minutes_since_open=minutes)
    verdict = decision(observed)
    assert verdict.allowed is allowed and verdict.reason == reason


@pytest.mark.parametrize("change", [
    {"halted": None}, {"halted": "False"}, {"halted": True},
    {"catalyst_present": None}, {"catalyst_present": "False"}, {"catalyst_present": True},
    {"data_quality_ok": None}, {"data_quality_ok": False}, {"data_quality_ok": "True"},
    {"data_quality_flags": ["MD_STALE"]}, {"data_integrity_flags": ["FOREIGN_SECURITY"]},
    {"bid": None}, {"ask": None}, {"bid": 0.}, {"ask": 0.},
    {"bid": 110.02}, {"bid": 110.01}, {"ask": float("nan")},
    {"last_price": float("inf")}, {"last_price": True},
    {"vwap": float("nan")}, {"atr": float("nan")}, {"atr": 0.},
    {"quote_evidence": None}, {"ssr": "False"},
    {"spread": float("nan")}, {"spread": -0.1}, {"spread": 0.01},
])
def test_required_missing_invalid_and_unsafe_facts_never_look_safe(change):
    assert decision(facts(candidate(**change))).allowed is False


@pytest.mark.parametrize("status", [None, False, True])
def test_ssr_optional_selection_metadata_is_preserved_not_execution_permission(status):
    measured = facts(candidate(ssr=status))
    assert measured.ssr_flag is status
    assert decision(measured).allowed


@pytest.mark.parametrize("changes", [{"spy_trending_up": None}, {"qqq_trending_down": "False"},
    {"spy_trending_down": True}, {"major_macro_event_window": None},
    {"major_macro_event_window": True}])
def test_unknown_and_hostile_required_regime_facts_veto(changes):
    assert not decision(regime=replace(calm(), **changes)).allowed


def test_absent_aggregate_regime_cannot_supply_calm_index_facts():
    regime = build_market_regime_facts(None)
    assert regime.spy_trending_up is None and regime.major_macro_event_window is None
    assert decision(regime=regime).reason == "MACRO_EVENT_STATE_UNKNOWN"


@pytest.mark.parametrize("offset,source,flags", [
    (timedelta(seconds=1), "LAST_TRADE", ()),
    (timedelta(days=-1), "LAST_TRADE", ()),
    (timedelta(0), "UNKNOWN", ()),
    (timedelta(0), "LAST_TRADE", ("MD_TIMESTAMP_FUTURE",)),
])
def test_existing_quote_time_owner_preserves_future_stale_unknown_and_history(offset, source, flags):
    row = candidate(quote_evidence=quote_evidence(NOW + offset, source, flags))
    assert not decision(facts(row)).allowed


@pytest.mark.parametrize("flags", [True, 0, ("UNRECOGNIZED", ["MD_STALE"])])
@pytest.mark.parametrize("with_snapshot", [False, True], ids=["row-quote", "retained-row-quote"])
def test_malformed_quote_rejection_flags_refuse_without_aborting_p03_evaluation(flags, with_snapshot):
    evidence = quote_evidence(NOW, "LAST_TRADE")
    evidence["rejection_flags"] = flags
    row = candidate(quote_evidence=evidence)
    snapshot = MarketSnapshot(
        symbol="MRV", last=110., bid=109.99, ask=110.01, asof_utc=NOW,
        market_timestamp_utc=NOW, timestamp_source="LAST_TRADE",
    ) if with_snapshot else None
    verdict = decision(facts(row, snapshot))
    assert not verdict.allowed and verdict.reason == "QUOTE_TIME_UNKNOWN_OR_INVALID"


def test_malformed_snapshot_quality_flags_refuse_instead_of_using_candidate_quote():
    snapshot = MarketSnapshot(
        symbol="MRV", last=110., bid=109.99, ask=110.01, asof_utc=NOW,
        market_timestamp_utc=NOW, timestamp_source="LAST_TRADE",
        data_quality_flags=(["MD_STALE"],),
    )
    measured = facts(candidate(), snapshot)
    assert not decision(measured).allowed
    assert measured.source_fact_errors == ("INVALID_SNAPSHOT_QUALITY_FLAGS",)


@pytest.mark.parametrize("change", [{"last": float("nan")}, {"last": None},
    {"ask": None}, {"bid": 120.}, {"symbol": "FOREIGN"}, {"con_id": 999},
    {"market_timestamp_utc": NOW + timedelta(seconds=1)},
    {"data_quality_flags": ("MD_STALE",)}])
def test_bad_snapshot_does_not_fallback_to_valid_candidate_quote(change):
    row = candidate(con_id=123)
    snapshot = MarketSnapshot(symbol="MRV", con_id=123, last=110., bid=109.99, ask=110.01,
        asof_utc=NOW, market_timestamp_utc=NOW, timestamp_source="LAST_TRADE")
    measured = facts(row, replace(snapshot, **change))
    assert not decision(measured).allowed


def test_valid_snapshot_owns_quote_and_preserves_selection_input():
    row = candidate(last_price=9., bid=8., ask=10., spread=2.)
    snapshot = MarketSnapshot(symbol="MRV", last=110., bid=109.99, ask=110.01,
        asof_utc=NOW, market_timestamp_utc=NOW, timestamp_source="LAST_TRADE")
    measured = facts(row, snapshot)
    assert measured.last == 110. and measured.bid == 109.99
    assert decision(measured).allowed
    assert row.last_price == 9.


@pytest.mark.parametrize("field", ["failed_breakout_up_flag", "rejection_wick_up_flag"])
def test_malformed_optional_markers_are_not_positive_evidence(field):
    row = candidate(**{**dict(failed_breakout_up_flag=False, rejection_wick_up_flag=False), field: "False"})
    assert not decision(facts(row)).allowed


@pytest.mark.parametrize("field", ["last", "atr", "vwap", "bid", "ask", "spread"])
def test_unrepresentable_integer_is_refused_without_crash(field):
    assert not decision(replace(facts(), **{field: 10 ** 1000})).allowed


def test_adapter_unrepresentable_integer_is_refused_without_crash():
    assert not decision(facts(candidate(last_price=10 ** 1000))).allowed


@pytest.mark.parametrize("field", ["volume_deceleration_flag", "failed_breakout_up_flag",
    "failed_breakout_down_flag", "rejection_wick_up_flag", "rejection_wick_down_flag", "ssr_flag"])
def test_direct_policy_does_not_treat_malformed_marker_as_support(field):
    assert decision(replace(facts(), **{field: "False"})).reason == "INVALID_SOURCE_FACTS"


def test_direct_policy_decimal_spread_is_not_rejected_for_binary_subtraction_error():
    measured = replace(facts(), spread=0.02)
    assert measured.spread != measured.ask - measured.bid
    assert decision(measured).allowed
    assert not decision(replace(measured, spread=0.01)).allowed


def test_p03_runner_accepts_scanner_rounded_spread_and_rejects_conflicting_spread(monkeypatch, capsys):
    from src.scanner.scanner_runner import _spread_values

    monkeypatch.setattr(
        "src.strategies.mean_reversion.strategy.build_market_regime_facts", lambda _: calm(),
    )
    set_config_overrides({
        "SELECTED_STRATEGY": "mean_reversion", "RUN_MODE": "SIM",
        "MEAN_REVERSION_STRATEGY_ENABLED": True, "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "SCANNER_DATA_SOURCE": "IBKR", "SESSION_PHASE_OVERRIDE": "",
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    bid, ask = 109.99, 110.010049
    published_spread, _ = _spread_values(SimpleNamespace(bid=bid, ask=ask))
    assert published_spread == 0.02 and published_spread != ask - bid
    valid = candidate(bid=bid, ask=ask, spread=published_spread)
    conflicting = candidate(symbol="BAD", bid=bid, ask=ask, spread=0.0201)
    assert facts(valid).spread == ask - bid
    intents = StrategyRunner().process(
        strategy_key="mean_reversion", watchlist=[conflicting, valid], snapshots={},
        session_label="RTH", timestamp_utc=NOW.isoformat(), mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == ["MRV"]
    assert "symbol=BAD decision=SKIP reason=INVALID_SOURCE_FACTS" in capsys.readouterr().out


@pytest.mark.parametrize("bad_marker", [
    {},
    {"volume_deceleration_flag": "false"},
    {"failed_breakout_up_flag": 1},
    {"failed_breakout_down_flag": []},
    {"rejection_wick_up_flag": 0},
    {"rejection_wick_down_flag": "true"},
], ids=["qualified-fixture", "volume", "breakout-up", "breakout-down", "wick-up", "wick-down"])
def test_selected_p03_rejects_malformed_exhaustion_evidence(bad_marker, monkeypatch, capsys):
    monkeypatch.setattr(
        "src.strategies.mean_reversion.strategy.build_market_regime_facts",
        lambda _: calm(),
    )
    set_config_overrides({
        "SELECTED_STRATEGY": "mean_reversion", "RUN_MODE": "SIM",
        "MEAN_REVERSION_STRATEGY_ENABLED": True, "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "SCANNER_DATA_SOURCE": "IBKR", "SESSION_PHASE_OVERRIDE": "",
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    row = candidate(**{"volume_deceleration_flag": True, **bad_marker})
    intents = StrategyRunner().process(
        strategy_key="mean_reversion", watchlist=[row], snapshots={},
        session_label="RTH", timestamp_utc=NOW.isoformat(), mode=RunMode.SIM,
        session_phase="RTH_MID",
    )

    if bad_marker:
        assert intents == []
        assert "reason=INVALID_SOURCE_FACTS" in capsys.readouterr().out
    else:
        assert len(intents) == 1
        assert intents[0].direction == "SHORT"
        assert intents[0].stop_loss_price == 110.75


@pytest.mark.parametrize("field", ["data_quality_flags", "data_integrity_flags"])
@pytest.mark.parametrize("malformed", [True, 0, "MD_STALE", [[]]])
def test_p03_rejects_malformed_scanner_quality_and_continues(field, malformed, monkeypatch, capsys):
    monkeypatch.setattr(
        "src.strategies.mean_reversion.strategy.build_market_regime_facts",
        lambda _: calm(),
    )
    set_config_overrides({
        "SELECTED_STRATEGY": "mean_reversion", "RUN_MODE": "SIM",
        "MEAN_REVERSION_STRATEGY_ENABLED": True, "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "SCANNER_DATA_SOURCE": "IBKR", "SESSION_PHASE_OVERRIDE": "",
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    malformed_row = candidate(symbol="BAD", **{field: malformed})
    intents = StrategyRunner().process(
        strategy_key="mean_reversion", watchlist=[malformed_row, candidate()], snapshots={},
        session_label="RTH", timestamp_utc=NOW.isoformat(), mode=RunMode.SIM,
        session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == ["MRV"]
    assert "symbol=BAD decision=SKIP reason=INVALID_SOURCE_FACTS" in capsys.readouterr().out


@pytest.mark.parametrize("candidate_id, snapshot_id, admitted", [
    (123, None, False),
    (None, 123, False),
    (123, 123.0, False),
    (1, True, False),
    (0, 0, False),
    ("123", "123", False),
    (123, 123, True),
    (None, None, True),
])
def test_p03_runner_binds_snapshot_to_candidate_contract(
    candidate_id, snapshot_id, admitted, monkeypatch, capsys,
):
    monkeypatch.setattr(
        "src.strategies.mean_reversion.strategy.build_market_regime_facts", lambda _: calm(),
    )
    set_config_overrides({
        "SELECTED_STRATEGY": "mean_reversion", "RUN_MODE": "SIM",
        "MEAN_REVERSION_STRATEGY_ENABLED": True, "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "SCANNER_DATA_SOURCE": "IBKR", "SESSION_PHASE_OVERRIDE": "",
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    snapshot = MarketSnapshot(
        symbol="MRV", con_id=snapshot_id, last=110., bid=109.99, ask=110.01,
        asof_utc=NOW, market_timestamp_utc=NOW, timestamp_source="LAST_TRADE",
    )
    intents = StrategyRunner().process(
        strategy_key="mean_reversion",
        watchlist=[candidate(con_id=candidate_id), candidate(symbol="NEXT")],
        snapshots={"MRV": snapshot},
        session_label="RTH", timestamp_utc=NOW.isoformat(), mode=RunMode.SIM,
        session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == (["MRV", "NEXT"] if admitted else ["NEXT"])
    if not admitted:
        assert "symbol=MRV decision=SKIP reason=INVALID_SOURCE_FACTS" in capsys.readouterr().out


@pytest.mark.parametrize("market_type, returned_type, confirmed, admitted", [
    ("UNKNOWN", "UNKNOWN", False, True),
    ("LIVE", "LIVE", True, True),
    ("UNKNOWN", "LIVE", True, True),
    ("DELAYED", "DELAYED", True, False),
    ("FROZEN", "FROZEN", True, False),
    ("DELAYED_FROZEN", "DELAYED_FROZEN", True, False),
    ("FROZEN", "LIVE", True, False),
    ("LIVE", "LIVE", False, False),
    ("LIVE", "UNKNOWN", True, False),
    ("UNKNOWN", "UNKNOWN", "false", False),
])
def test_p03_runner_refuses_explicit_nonlive_or_contradictory_quote_source(
    market_type, returned_type, confirmed, admitted, monkeypatch, capsys,
):
    monkeypatch.setattr(
        "src.strategies.mean_reversion.strategy.build_market_regime_facts", lambda _: calm(),
    )
    set_config_overrides({
        "SELECTED_STRATEGY": "mean_reversion", "RUN_MODE": "SIM",
        "MEAN_REVERSION_STRATEGY_ENABLED": True, "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "SCANNER_DATA_SOURCE": "IBKR", "SESSION_PHASE_OVERRIDE": "",
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    snapshot = MarketSnapshot(
        symbol="MRV", con_id=123, last=110., bid=109.99, ask=110.01,
        asof_utc=NOW, market_timestamp_utc=NOW, timestamp_source="LAST_TRADE",
        market_data_type=market_type, returned_market_data_type=returned_type, market_data_type_confirmed=confirmed,
        requested_market_data_type="DELAYED",
    )
    intents = StrategyRunner().process(
        strategy_key="mean_reversion", watchlist=[candidate(con_id=123), candidate(symbol="NEXT")],
        snapshots={"MRV": snapshot}, session_label="RTH", timestamp_utc=NOW.isoformat(),
        mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == (["MRV", "NEXT"] if admitted else ["NEXT"])
    if not admitted:
        assert "UNVERIFIED_SNAPSHOT_MARKET_DATA_TYPE" in facts(candidate(con_id=123), snapshot).source_fact_errors
        assert "symbol=MRV decision=SKIP reason=INVALID_SOURCE_FACTS" in capsys.readouterr().out


@pytest.mark.parametrize("contract_id", [0, -1, True, 123.0, "123"])
def test_p03_candidate_only_quote_refuses_invalid_contract_id(contract_id, monkeypatch, capsys):
    monkeypatch.setattr(
        "src.strategies.mean_reversion.strategy.build_market_regime_facts", lambda _: calm(),
    )
    set_config_overrides({
        "SELECTED_STRATEGY": "mean_reversion", "RUN_MODE": "SIM",
        "MEAN_REVERSION_STRATEGY_ENABLED": True, "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "SCANNER_DATA_SOURCE": "IBKR", "SESSION_PHASE_OVERRIDE": "",
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    intents = StrategyRunner().process(
        strategy_key="mean_reversion",
        watchlist=[
            candidate(symbol="BAD", con_id=contract_id),
            candidate(symbol="IDENTIFIED", con_id=123),
            candidate(symbol="SYMBOL_ONLY", con_id=None),
        ],
        snapshots={}, session_label="RTH", timestamp_utc=NOW.isoformat(),
        mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == ["IDENTIFIED", "SYMBOL_ONLY"]
    assert "symbol=BAD decision=SKIP reason=INVALID_SOURCE_FACTS" in capsys.readouterr().out


@pytest.mark.parametrize("row", [
    # Even ordered ranges can exclude the trade. A stop buffer can hide this.
    candidate(symbol="BAD", hod=109.90, lod=109.),
    long_candidate(symbol="BAD", hod=91., lod=90.10),
    candidate(symbol="BAD", lod=110.10),
    long_candidate(symbol="BAD", hod=89.90),
    candidate(symbol="BAD", hod=110., lod=111.),
    long_candidate(symbol="BAD", hod=89., lod=90.),
    candidate(symbol="BAD", hod=110., lod=0.),
    candidate(symbol="BAD", hod=110., lod=-1.),
    long_candidate(symbol="BAD", hod=0., lod=None),
    long_candidate(symbol="BAD", hod=-1., lod=None),
], ids=["short-above-high", "long-below-low", "short-below-low", "long-above-high",
        "short-inverted", "long-inverted", "zero-low", "negative-low", "zero-high", "negative-high"])
def test_selected_p03_refuses_invalid_session_range(row, monkeypatch, capsys):
    monkeypatch.setattr(
        "src.strategies.mean_reversion.strategy.build_market_regime_facts",
        lambda _: calm(),
    )
    set_config_overrides({
        "SELECTED_STRATEGY": "mean_reversion", "RUN_MODE": "SIM",
        "MEAN_REVERSION_STRATEGY_ENABLED": True, "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "SCANNER_DATA_SOURCE": "IBKR", "SESSION_PHASE_OVERRIDE": "",
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    valid = candidate(hod=110., lod=109.)
    intents = StrategyRunner().process(
        strategy_key="mean_reversion", watchlist=[row, valid], snapshots={},
        session_label="RTH", timestamp_utc=NOW.isoformat(), mode=RunMode.SIM,
        session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == ["MRV"]
    assert "symbol=BAD decision=SKIP reason=INVALID_SESSION_RANGE" in capsys.readouterr().out


@pytest.mark.parametrize("symbol", [123, True, ["MRV"], "  "], ids=["integer", "bool", "list", "blank"])
def test_p03_runner_skips_a_malformed_symbol_before_snapshot_lookup(monkeypatch, symbol):
    monkeypatch.setattr(
        "src.strategies.mean_reversion.strategy.build_market_regime_facts", lambda _: calm(),
    )
    set_config_overrides({
        "SELECTED_STRATEGY": "mean_reversion", "RUN_MODE": "SIM",
        "MEAN_REVERSION_STRATEGY_ENABLED": True, "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "SCANNER_DATA_SOURCE": "IBKR", "SESSION_PHASE_OVERRIDE": "",
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    result = StrategyRunner().process(
        strategy_key="mean_reversion", watchlist=[candidate(symbol=symbol), candidate()], snapshots={},
        session_label="RTH", timestamp_utc=NOW.isoformat(), mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in result] == ["MRV"]


@pytest.mark.parametrize(("changes", "admitted"), [
    ({"asof_utc": NOW + timedelta(seconds=1)}, False),
    ({"asof_utc": NOW - timedelta(seconds=3)}, False),
    ({"asof_utc": NOW.replace(tzinfo=None)}, False),
    ({"asof_utc": "unverified"}, False),
    ({"asof_utc": None}, False),
    ({"request_completed_at_utc": NOW - timedelta(seconds=2)}, False),
    ({"request_started_at_utc": NOW + timedelta(seconds=1)}, False),
    ({"field_received_at_utc": {"ask": NOW + timedelta(seconds=1)}}, False),
    ({"field_received_at_utc": ["unverified"]}, False),
    ({"snapshot_complete": True, "request_completed_at_utc": NOW}, False),
    ({"snapshot_complete": False, "snapshot_completed_at_utc": NOW}, False),
    ({"completion_reason": "snapshot_end"}, False),
    ({"completion_reason": "timeout", "request_completed_at_utc": NOW}, False),
    ({"broker_errors": [{"code": 10197}], "request_completed_at_utc": NOW}, False),
    ({"snapshot_complete": "true", "snapshot_completed_at_utc": NOW}, False),
    ({"snapshot_complete": True, "snapshot_completed_at_utc": NOW - timedelta(seconds=2),
      "request_completed_at_utc": NOW}, False),
    ({"snapshot_complete": True, "snapshot_completed_at_utc": NOW - timedelta(milliseconds=500),
      "request_completed_at_utc": NOW, "field_received_at_utc": {"ask": NOW}}, False),
    ({"snapshot_complete": True, "snapshot_completed_at_utc": NOW,
      "request_completed_at_utc": NOW, "field_received_at_utc": {"ask": NOW}}, True),
    ({"request_started_at_utc": NOW - timedelta(seconds=2),
      "request_completed_at_utc": NOW, "field_received_at_utc": {"ask": NOW},
      "completion_reason": "required_fields"}, True),
    ({"field_availability": {"bid": True, "ask": False, "last": True}}, False),
    ({"field_availability": {"last": 1}}, False),
    ({"field_availability": ["bid", "ask", "last"]}, False),
    ({"missing_fields_observed_at_utc": {"bid": NOW.isoformat()}}, False),
    ({"missing_fields_observed_at_utc": None}, False),
    ({"field_availability": {"bid": True, "ask": True, "last": True, "volume": False},
      "missing_fields_observed_at_utc": {"volume": NOW.isoformat()}}, True),
])
def test_p03_runner_checks_snapshot_receipt(changes, admitted, monkeypatch):
    monkeypatch.setattr(
        "src.strategies.mean_reversion.strategy.build_market_regime_facts", lambda _: calm(),
    )
    set_config_overrides({
        "SELECTED_STRATEGY": "mean_reversion", "RUN_MODE": "SIM",
        "MEAN_REVERSION_STRATEGY_ENABLED": True, "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "SCANNER_DATA_SOURCE": "IBKR", "SESSION_PHASE_OVERRIDE": "",
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    snapshot = MarketSnapshot(
        symbol="MRV", con_id=123, last=110., bid=109.99, ask=110.01,
        asof_utc=NOW, market_timestamp_utc=NOW - timedelta(seconds=1), timestamp_source="LAST_TRADE",
    )
    intents = StrategyRunner().process(
        strategy_key="mean_reversion", watchlist=[candidate(con_id=123), candidate(symbol="NEXT")],
        snapshots={"MRV": replace(snapshot, **changes)}, session_label="RTH", timestamp_utc=NOW.isoformat(),
        mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == (["MRV", "NEXT"] if admitted else ["NEXT"])


@pytest.mark.parametrize("make_row", [candidate, long_candidate])
def test_no_enabled_setup_families_produces_no_proposal(make_row):
    measured = facts(make_row())
    assert decision(measured).allowed
    policy = MeanReversionStrategyPolicy(MeanReversionPolicyConfig(
        enable_failed_breakout_reversion=False,
        enable_vwap_extension_snapback=False,
        enable_ema_stretch_reversion=False,
        enable_exhaustion_spike_time_reversion=False,
    ))

    result = policy.evaluate_symbol(measured, calm())

    assert not result.allowed
    assert result.reason == "NO_ENABLED_SETUP_FAMILY"
    assert result.intent is None


@pytest.mark.parametrize("name", ["vwap", "ema9", "ema20"])
@pytest.mark.parametrize("bad", [0., -1.])
def test_invalid_supplied_mean_cannot_be_hidden_by_fallback(name, bad):
    assert decision(facts(candidate(**{name: None}))).allowed
    refused = decision(facts(candidate(**{name: bad})))
    assert not refused.allowed and refused.intent is None


@pytest.mark.parametrize("field", ["session_label", "session_phase"])
@pytest.mark.parametrize("conflict", ["PRE", "AFTER", "RTH_OPEN", "POWER_HOUR", True, ""])
def test_selected_p03_dispatch_cannot_relabel_a_conflicting_scanner_row(
        field, conflict, monkeypatch, capsys):
    monkeypatch.setattr(
        "src.strategies.mean_reversion.strategy.build_market_regime_facts", lambda _: calm(),
    )
    set_config_overrides({
        "SELECTED_STRATEGY": "mean_reversion", "RUN_MODE": "SIM",
        "MEAN_REVERSION_STRATEGY_ENABLED": True, "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "SCANNER_DATA_SOURCE": "IBKR", "SESSION_PHASE_OVERRIDE": "",
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    rows = [candidate(symbol="BAD", **{field: conflict}),
            candidate(symbol="MATCH", session_label="REG", session_phase="MIDDAY"),
            candidate(symbol="ABSENT", session_label=None, session_phase=None)]
    intents = StrategyRunner().process(
        strategy_key="mean_reversion", watchlist=rows, snapshots={},
        session_label="RTH", timestamp_utc=NOW.isoformat(), mode=RunMode.SIM,
        session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == ["MATCH", "ABSENT"]
    assert "symbol=BAD decision=SKIP reason=SESSION_OR_TIME_UNKNOWN_OR_DISALLOWED" in capsys.readouterr().out


@pytest.mark.parametrize("scope", ["scanner", "dispatch"])
@pytest.mark.parametrize(("day", "clock", "phase", "rejection"), [
    ("13", "14:29:59.999999", "OPENING_0_30", "SESSION_OR_TIME_UNKNOWN_OR_DISALLOWED"),
    ("13", "14:30:00", "OPENING_0_30", "TOO_EARLY_AFTER_OPEN"),
    ("13", "14:35:00", "OPENING_0_30", None),
    ("13", "15:00:00", "MORNING", None),
    ("13", "15:30:00", "MORNING", None),
    ("13", "15:30:00", "OPENING_0_30", "SESSION_OR_TIME_UNKNOWN_OR_DISALLOWED"),
    ("13", "17:00:00", "MORNING", "SESSION_OR_TIME_UNKNOWN_OR_DISALLOWED"),
    ("13", "20:30:59.999999", "POWER_HOUR", None),
    ("13", "20:31:00", "POWER_HOUR", "TOO_LATE_IN_SESSION"),
    ("13", "21:00:00", "POWER_HOUR", "SESSION_OR_TIME_UNKNOWN_OR_DISALLOWED"),
    ("27", "17:59:59.999999", "MIDDAY", None),
    ("27", "18:00:00", "MIDDAY", "SESSION_OR_TIME_UNKNOWN_OR_DISALLOWED"),
])
def test_selected_p03_native_session_labels_follow_reviewed_clock(
        day, clock, phase, rejection, scope, monkeypatch, capsys):
    now = datetime.fromisoformat(f"2026-11-{day}T{clock}+00:00")
    monkeypatch.setattr(
        "src.strategies.mean_reversion.strategy.build_market_regime_facts", lambda _: calm(),
    )
    set_config_overrides({
        "SELECTED_STRATEGY": "mean_reversion", "RUN_MODE": "SIM",
        "MEAN_REVERSION_STRATEGY_ENABLED": True, "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "SCANNER_DATA_SOURCE": "IBKR", "SESSION_PHASE_OVERRIDE": "",
        "MARKET_HOLIDAYS": set(), "MARKET_HALF_DAYS": {now.date()} if day == "27" else set(),
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    row = candidate(session_label="RTH", session_phase=phase if scope == "scanner" else None,
                    quote_evidence=quote_evidence(now, "LAST_TRADE"))
    intents = StrategyRunner().process(
        strategy_key="mean_reversion", watchlist=[row], snapshots={},
        session_label="RTH" if scope == "scanner" else phase,
        timestamp_utc=now.isoformat(), mode=RunMode.SIM, session_phase=market_session_phase(now),
    )

    if rejection is None:
        assert [intent.symbol for intent in intents] == [row.symbol]
    else:
        assert intents == []
        assert f"symbol={row.symbol} decision=SKIP reason={rejection}" in capsys.readouterr().out
