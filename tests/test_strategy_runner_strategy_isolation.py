"""Dispatch isolation using real registered adapters, never prepared intents."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.domain.market_snapshot import MarketSnapshot
from src.strategy.strategy_runner import StrategyRunner


@pytest.fixture(autouse=True)
def config():
    set_config_overrides(None)
    yield
    set_config_overrides(None)


def configure(selected, **overrides):
    set_config_overrides({
        "SELECTED_STRATEGY": selected,
        "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "STATISTICAL_INTRADAY_MOMENTUM_STRATEGY_ENABLED": True,
        "MEAN_REVERSION_STRATEGY_ENABLED": True,
        "RUN_MODE": "SIM", "SCANNER_DATA_SOURCE": "IBKR",
        "ROSS_VALIDATION_OVERRIDE_ENABLED": False,
        "LIVE_EXECUTION_PROBE_MODE": False,
        **overrides,
    })


def dispatch(runner, key, *, mode=RunMode.SIM, candidate=None, snapshots=None):
    return runner.process(
        strategy_key=key, watchlist=[candidate or {"symbol": "TEST"}],
        snapshots=snapshots or {}, session_label="RTH", timestamp_utc="2026-11-13T16:30:00+00:00",
        mode=mode, session_phase="RTH_MID",
    )


def eligible_candidate(**changes):
    return {"symbol": "TEST", "last_price": 100., "gap_pct": 8., "rvol": 3.,
            "dollar_volume": 50_000_000., "bid": 99.99, "ask": 100.01,
            "float_millions": 50., "data_quality_flags": [], **changes}


@pytest.mark.parametrize("key", ["statistical_intraday_momentum", "mean_reversion"])
def test_non_ross_reaches_its_actual_adapter_with_ross_disabled(key, capsys):
    configure(key)
    runner = StrategyRunner()
    assert len(runner.strategies) == 1
    assert dispatch(runner, key) == []
    out = capsys.readouterr().out
    expected = "[SIMOM][EVAL]" if key.startswith("statistical") else "[MEAN_REVERSION][CYCLE]"
    assert expected in out
    assert "[STRATEGY_RUNNER] invoking RossMomentumStrategyV1" not in out


def test_selected_disabled_ross_still_fails_closed():
    configure("ross_momentum")
    runner = StrategyRunner()
    assert runner.strategies == []
    with pytest.raises(RuntimeError, match="ROSS STRATEGY DISABLED"):
        dispatch(runner, "ross_momentum")


def test_ross_disabled_after_registration_cannot_dispatch_in_mixed_batch(capsys):
    configure("ross_momentum", ROSS_MOMENTUM_STRATEGY_ENABLED=True)
    runner = StrategyRunner()
    assert runner.strategies[0].name == "RossMomentumStrategyV1"
    configure("statistical_intraday_momentum")
    # Stale/injected registry must not bypass the current per-owner enable flag.
    assert dispatch(runner, "statistical_intraday_momentum") == []
    assert "[STRATEGY_RUNNER] invoking RossMomentumStrategyV1" not in capsys.readouterr().out


def test_current_p02_sim_adapter_emits_own_intent_without_ross():
    configure("statistical_intraday_momentum")
    intents = dispatch(StrategyRunner(), "statistical_intraday_momentum", candidate=eligible_candidate())
    assert len(intents) == 1
    assert intents[0].strategy_name == "StatisticalIntradayMomentum"
    assert not intents[0].synthetic
    assert intents[0].stop_loss_price == 99.
    assert intents[0].take_profit_price == 102.
    # This is the existing gap/RVOL adapter contract, not the disconnected
    # bar-based statistical signal engine or a positive Core execution proof.


@pytest.mark.parametrize("changes, reason", [
    ({"last_price": float("nan")}, "INVALID_LAST_PRICE"),
    ({"last_price": True}, "INVALID_LAST_PRICE"),
    ({"last_price": 0.0}, "INVALID_LAST_PRICE"),
    ({"gap_pct": float("nan")}, "INVALID_GAP"),
    ({"gap_pct": None, "pct_change": float("inf")}, "INVALID_GAP"),
    ({"rvol": float("inf")}, "INVALID_RVOL"),
    ({"dollar_volume": float("inf")}, "INVALID_DOLLAR_VOLUME"),
    ({"dollar_volume": "50000000"}, "INVALID_DOLLAR_VOLUME"),
    ({"bid": 100.02, "ask": 100.01}, "INVALID_BID_ASK"),
    ({"bid": 0.0}, "INVALID_BID_ASK"),
    ({"bid": None, "ask": None, "spread": float("nan")}, "INVALID_SPREAD"),
    ({"bid": None, "ask": None, "spread": -0.01}, "INVALID_SPREAD"),
])
def test_p02_adapter_rejects_invalid_market_facts(changes, reason, capsys):
    configure("statistical_intraday_momentum")
    assert dispatch(StrategyRunner(), "statistical_intraday_momentum",
                    candidate=eligible_candidate(**changes)) == []
    assert reason in capsys.readouterr().out


def test_p02_adapter_rejects_invalid_snapshot_without_borrowing_candidate_price(capsys):
    configure("statistical_intraday_momentum")
    snapshot = MarketSnapshot(symbol="TEST", bid=99.99, ask=100.01, last=float("inf"),
                              asof_utc=datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc))
    assert dispatch(StrategyRunner(), "statistical_intraday_momentum",
                    candidate=eligible_candidate(), snapshots={"TEST": snapshot}) == []
    assert "INVALID_LAST_PRICE" in capsys.readouterr().out


@pytest.mark.parametrize("use_snapshot", [False, True], ids=["candidate", "snapshot"])
@pytest.mark.parametrize("price, eligible", [(4.99, False), (5., True), (200., True), (200.01, False)])
def test_p02_adapter_checks_selected_price_against_universe(use_snapshot, price, eligible, capsys):
    key = "statistical_intraday_momentum"
    configure(key)
    candidate = eligible_candidate(last_price=price, bid=price - .01, ask=price + .01)
    snapshots = {}
    if use_snapshot:
        candidate = eligible_candidate()
        snapshots["TEST"] = MarketSnapshot(
            symbol="TEST", bid=price - .01, ask=price + .01, last=price,
            asof_utc=datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc),
        )
    intents = dispatch(StrategyRunner(), key, candidate=candidate, snapshots=snapshots)
    if eligible:
        assert len(intents) == 1
    else:
        assert intents == []
        assert "PRICE_OUTSIDE_UNIVERSE" in capsys.readouterr().out


@pytest.mark.parametrize("last_price", [0.005, 0.01, 1.79e308], ids=["stop-above", "stop-equal", "target-overflow"])
def test_p02_adapter_rejects_invalid_derived_protection_prices(last_price, capsys):
    configure("statistical_intraday_momentum")
    candidate = eligible_candidate(last_price=last_price, bid=last_price, ask=last_price)
    assert dispatch(StrategyRunner(), "statistical_intraday_momentum", candidate=candidate) == []
    assert "INVALID_PROTECTION_PRICES" in capsys.readouterr().out


@pytest.mark.parametrize("ross_enabled", [False, True])
@pytest.mark.parametrize("changes", [{"rvol": 1.49}, {"gap_pct": 1.99},
    {"dollar_volume": 19_999_999.}, {"data_quality_flags": ["MD_TIMEOUT"]}])
def test_p02_adapter_rejections_do_not_inherit_ross_fallback(changes, ross_enabled, monkeypatch):
    configure("statistical_intraday_momentum", SCANNER_DATA_SOURCE="MOCK",
              ROSS_MOMENTUM_STRATEGY_ENABLED=ross_enabled,
              ROSS_VALIDATION_OVERRIDE_ENABLED=True)
    monkeypatch.setenv("FORCE_EXECUTION_WINDOW", "1")
    assert dispatch(StrategyRunner(), "statistical_intraday_momentum",
                    candidate=eligible_candidate(**changes)) == []


def test_p02_default_activation_veto_is_preserved_in_paper():
    configure("statistical_intraday_momentum", RUN_MODE="PAPER")
    assert dispatch(StrategyRunner(), "statistical_intraday_momentum", mode=RunMode.PAPER,
                    candidate=eligible_candidate()) == []


def test_real_p02_adapter_outputs_obey_existing_e22_budget():
    from src.e22.strategy_scalability_and_arbitration import E22PolicyConfig, apply_e22_arbitration_layer
    configure("statistical_intraday_momentum")
    runner = StrategyRunner()
    produced = runner.process(
        strategy_key="statistical_intraday_momentum",
        watchlist=[eligible_candidate(), eligible_candidate(symbol="PEER")], snapshots={},
        session_label="RTH", timestamp_utc="2026-11-13T16:30:00+00:00",
        mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert len(produced) == 2
    allowed, artifact = apply_e22_arbitration_layer(produced, E22PolicyConfig(
        enabled=True, strategy_max_intents={"StatisticalIntradayMomentum": 1},
    ))
    assert len(allowed) == 1
    assert any(allowed[0] is intent for intent in produced)
    assert artifact.suppression_counts_by_reason_code["BUDGET_DENY"] == 1
    assert all(intent.strategy_name == "StatisticalIntradayMomentum" for intent in produced)


@pytest.mark.parametrize("snapshot_changes, reason", [
    ({"symbol": "FOREIGN"}, "FOREIGN_QUOTE_SYMBOL"),
    ({"con_id": 43}, "FOREIGN_QUOTE_SECURITY"),
    ({"last": None}, "INSUFFICIENT_DATA_LAST"),
    ({"bid": None}, "INCOMPLETE_SNAPSHOT_QUOTE"),
    ({"ask": None}, "INCOMPLETE_SNAPSHOT_QUOTE"),
    ({"data_quality_flags": ("MD_TIMEOUT",)}, "DATA_QUALITY_BLOCKED:MD_TIMEOUT"),
])
def test_p02_adapter_refuses_unusable_snapshot(snapshot_changes, reason, capsys):
    configure("statistical_intraday_momentum")
    snapshot = MarketSnapshot(**{
        "symbol": "TEST", "con_id": 42, "last": 110., "bid": 109.99, "ask": 110.01,
        "asof_utc": datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc),
        **snapshot_changes,
    })
    assert dispatch(StrategyRunner(), "statistical_intraday_momentum",
                    candidate=eligible_candidate(con_id=42), snapshots={"TEST": snapshot}) == []
    assert reason in capsys.readouterr().out


def test_p02_adapter_uses_a_complete_matching_snapshot_for_protection():
    configure("statistical_intraday_momentum")
    snapshot = MarketSnapshot(
        symbol="TEST", con_id=42, last=110., bid=109.99, ask=110.01,
        asof_utc=datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc),
    )
    intents = dispatch(StrategyRunner(), "statistical_intraday_momentum",
                       candidate=eligible_candidate(con_id=42), snapshots={"TEST": snapshot})
    assert len(intents) == 1
    assert intents[0].stop_loss_price == 108.9
    assert intents[0].take_profit_price == 112.2


@pytest.mark.parametrize("owner", ["candidate", "snapshot"])
@pytest.mark.parametrize("flag", ["MD_STALE", "MD_TIMESTAMP_FUTURE", "MD_TIMESTAMP_UNKNOWN", "STALE_SNAPSHOT"])
def test_p02_adapter_preserves_retained_quote_time_veto(owner, flag, capsys):
    configure("statistical_intraday_momentum")
    candidate = eligible_candidate(con_id=42, data_quality_flags=[flag] if owner == "candidate" else [])
    snapshot = MarketSnapshot(
        symbol="TEST", con_id=42, last=110., bid=109.99, ask=110.01,
        asof_utc=datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc),
        data_quality_flags=(flag,) if owner == "snapshot" else (),
    )

    assert dispatch(StrategyRunner(), "statistical_intraday_momentum",
                    candidate=candidate, snapshots={"TEST": snapshot}) == []
    assert f"DATA_QUALITY_BLOCKED:{flag}" in capsys.readouterr().out


@pytest.mark.parametrize("owner", ["candidate", "snapshot"])
@pytest.mark.parametrize("flags", [True, 0, "MD_STALE", ["MD_STALE", []], {"MD_STALE": False}])
def test_p02_malformed_quality_flags_refuse_without_aborting_next_symbol(owner, flags, capsys):
    configure("statistical_intraday_momentum")
    bad = eligible_candidate(
        symbol="BAD", data_quality_flags=flags if owner == "candidate" else [],
    )
    snapshot = MarketSnapshot(
        symbol="BAD", last=100., bid=99.99, ask=100.01,
        asof_utc=datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc),
        data_quality_flags=flags if owner == "snapshot" else (),
    )
    intents = StrategyRunner().process(
        strategy_key="statistical_intraday_momentum",
        watchlist=[bad, eligible_candidate(symbol="GOOD")], snapshots={"BAD": snapshot},
        session_label="RTH", timestamp_utc="2026-11-13T16:30:00+00:00", mode=RunMode.SIM,
        session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == ["GOOD"]
    assert "INVALID_DATA_QUALITY_FLAGS" in capsys.readouterr().out


@pytest.mark.parametrize("candidate_id, snapshot_id, admitted", [
    (42, None, False),
    (None, 42, False),
    (42, 42.0, False),
    (1, True, False),
    (0, 0, False),
    ("42", "42", False),
    (42, 42, True),
    (None, None, True),
])
def test_p02_runner_binds_snapshot_to_candidate_contract(
    candidate_id, snapshot_id, admitted, capsys,
):
    configure("statistical_intraday_momentum")
    snapshot = MarketSnapshot(
        symbol="TEST", con_id=snapshot_id, last=110., bid=109.99, ask=110.01,
        asof_utc=datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc),
    )
    intents = StrategyRunner().process(
        strategy_key="statistical_intraday_momentum",
        watchlist=[eligible_candidate(con_id=candidate_id), eligible_candidate(symbol="NEXT")],
        snapshots={"TEST": snapshot},
        session_label="RTH", timestamp_utc="2026-11-13T16:30:00+00:00",
        mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == (["TEST", "NEXT"] if admitted else ["NEXT"])
    if not admitted:
        assert "UNVERIFIED_QUOTE_SECURITY" in capsys.readouterr().out


@pytest.mark.parametrize("quote", [
    {"bid": None}, {"ask": None}, {"bid": None, "ask": None, "spread": .02},
    {"bid": None, "ask": None, "spread": None},
])
def test_p02_legacy_runner_requires_both_candidate_quote_sides(quote, capsys):
    configure("statistical_intraday_momentum")
    intents = StrategyRunner().process(
        strategy_key="statistical_intraday_momentum",
        watchlist=[eligible_candidate(symbol="BAD", **quote), eligible_candidate(symbol="GOOD")],
        snapshots={}, session_label="RTH", timestamp_utc="2026-11-13T16:30:00+00:00",
        mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == ["GOOD"]
    assert "INCOMPLETE_CANDIDATE_QUOTE" in capsys.readouterr().out


@pytest.mark.parametrize("contract_id", [0, -1, True, 42.0, "42"])
def test_p02_candidate_only_quote_refuses_invalid_contract_id(contract_id, capsys):
    configure("statistical_intraday_momentum")
    intents = StrategyRunner().process(
        strategy_key="statistical_intraday_momentum",
        watchlist=[
            eligible_candidate(symbol="BAD", con_id=contract_id),
            eligible_candidate(symbol="IDENTIFIED", con_id=42),
            eligible_candidate(symbol="SYMBOL_ONLY", con_id=None),
        ],
        snapshots={}, session_label="RTH", timestamp_utc="2026-11-13T16:30:00+00:00",
        mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == ["IDENTIFIED", "SYMBOL_ONLY"]
    assert "UNVERIFIED_QUOTE_SECURITY" in capsys.readouterr().out


@pytest.mark.parametrize("spread", [float("nan"), float("inf"), -0.02, True, 0.50],
                         ids=["nan", "infinity", "negative", "boolean", "contradicts-quote"])
def test_p02_candidate_only_quote_refuses_invalid_supplied_spread(spread, capsys):
    configure("statistical_intraday_momentum")
    snapshot = MarketSnapshot(
        symbol="SNAPSHOT", last=100., bid=99.99, ask=100.01,
        asof_utc=datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc),
    )
    intents = StrategyRunner().process(
        strategy_key="statistical_intraday_momentum",
        watchlist=[
            eligible_candidate(symbol="BAD", spread=spread),
            eligible_candidate(symbol="ROUNDED", bid=99.99998, ask=100.00001, spread=0.),
            eligible_candidate(symbol="SNAPSHOT", spread=spread),
        ],
        snapshots={"SNAPSHOT": snapshot},
        session_label="RTH", timestamp_utc="2026-11-13T16:30:00+00:00",
        mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == ["ROUNDED", "SNAPSHOT"]
    assert "symbol=BAD decision=SKIP reasons=['INVALID_SPREAD']" in capsys.readouterr().out


@pytest.mark.parametrize("row_type", [dict, SimpleNamespace], ids=["mapping", "object"])
@pytest.mark.parametrize("changes, reason", [
    ({"rejection_flags": ["MD_STALE"]}, "MD_STALE"),
    ({"rejection_flags": ["MD_TIMESTAMP_FUTURE"]}, "MD_TIMESTAMP_FUTURE"),
    ({"rejection_flags": ["MD_TIMESTAMP_UNKNOWN"]}, "MD_TIMESTAMP_UNKNOWN"),
    ({"rejection_flags": [True]}, "INVALID_QUOTE_EVIDENCE"),
    ({"rejection_flags": {"MD_STALE": False}}, "INVALID_QUOTE_EVIDENCE"),
])
def test_p02_runner_preserves_supplied_candidate_quote_evidence(row_type, changes, reason, capsys):
    configure("statistical_intraday_momentum")
    fresh = {"timestamp_utc": "2026-11-13T16:30:00+00:00", "timestamp_source": "LAST_TRADE",
             "rejection_flags": []}
    intents = StrategyRunner().process(
        strategy_key="statistical_intraday_momentum",
        watchlist=[
            row_type(**eligible_candidate(symbol="BAD", spread=.02, quote_evidence={**fresh, **changes})),
            row_type(**eligible_candidate(symbol="GOOD", spread=.02, quote_evidence=fresh)),
            row_type(**eligible_candidate(symbol="LEGACY", spread=.02)),
        ],
        snapshots={}, session_label="RTH", timestamp_utc="2026-11-13T16:30:00+00:00",
        mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == ["GOOD", "LEGACY"]
    assert "symbol=BAD decision=SKIP" in (output := capsys.readouterr().out)
    assert reason in output


@pytest.mark.parametrize("offset,admitted,reason", [
    (0, True, None), (-16, False, "MD_STALE"), (1, False, "MD_TIMESTAMP_FUTURE"),
])
def test_p02_runner_revalidates_matching_snapshot_quote_time(offset, admitted, reason, capsys):
    from datetime import timedelta

    configure("statistical_intraday_momentum", IBKR_SNAPSHOT_MAX_AGE_SECONDS=15)
    assessed_at = datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc)
    snapshot = MarketSnapshot(
        symbol="TEST", con_id=42, last=110., bid=109.99, ask=110.01,
        asof_utc=assessed_at, market_timestamp_utc=assessed_at + timedelta(seconds=offset),
        timestamp_source="LAST_TRADE",
    )
    intents = dispatch(
        StrategyRunner(), "statistical_intraday_momentum",
        candidate=eligible_candidate(con_id=42), snapshots={"TEST": snapshot},
    )
    assert bool(intents) is admitted
    if reason:
        assert f"QUOTE_EVIDENCE_BLOCKED:{reason}" in capsys.readouterr().out


@pytest.mark.parametrize("fault", [None, "trade_after_return", "acquired_after_dispatch", "field_after_return",
                                  "trade_after_snapshot_end", "price_callback_after_snapshot_end"])
def test_p02_runner_requires_coherent_matching_snapshot_receipts(fault, capsys):
    from datetime import timedelta

    configure("statistical_intraday_momentum", IBKR_SNAPSHOT_MAX_AGE_SECONDS=15)
    assessed = datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc)
    completed = assessed - timedelta(seconds=1)
    snapshot_end = completed - timedelta(microseconds=1)
    changes = {
        None: {},
        "trade_after_return": {"market_timestamp_utc": completed + timedelta(microseconds=1)},
        "acquired_after_dispatch": {"asof_utc": assessed + timedelta(microseconds=1)},
        "field_after_return": {"field_received_at_utc": {"last": assessed.isoformat()}},
        "trade_after_snapshot_end": {
            "snapshot_completed_at_utc": snapshot_end.isoformat(),
            "field_received_at_utc": {"last": snapshot_end.isoformat()},
        },
        "price_callback_after_snapshot_end": {
            "snapshot_completed_at_utc": snapshot_end.isoformat(), "market_timestamp_utc": snapshot_end,
            "field_received_at_utc": {"ask": completed.isoformat()},
        },
    }
    snapshot = MarketSnapshot(**{
        "symbol": "TEST", "con_id": 42, "last": 110., "bid": 109.99, "ask": 110.01,
        "asof_utc": assessed, "market_timestamp_utc": completed, "timestamp_source": "LAST_TRADE",
        "request_started_at_utc": (completed - timedelta(seconds=1)).isoformat(),
        "request_completed_at_utc": completed.isoformat(),
        "snapshot_completed_at_utc": completed.isoformat(), "snapshot_complete": True,
        "field_received_at_utc": {"last": completed.isoformat()},
        **changes[fault],
    })
    intents = StrategyRunner().process(
        strategy_key="statistical_intraday_momentum",
        watchlist=[eligible_candidate(con_id=42), eligible_candidate(symbol="NEXT")],
        snapshots={"TEST": snapshot}, session_label="RTH", timestamp_utc=assessed.isoformat(),
        mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == (["TEST", "NEXT"] if fault is None else ["NEXT"])
    if fault is not None:
        assert "QUOTE_EVIDENCE_BLOCKED:QUOTE_ACQUISITION_CLOCK_CONFLICT" in capsys.readouterr().out


@pytest.mark.parametrize("changes", [
    pytest.param({"snapshot_completed_at_utc": "2026-11-13T16:30:00+00:00"}, id="unclaimed-end"),
    pytest.param({"snapshot_complete": True}, id="claimed-end-without-receipt"),
    pytest.param({"completion_reason": "timeout"}, id="snapshot-timeout"),
    pytest.param({"broker_errors": [{"code": 10197}]}, id="broker-error"),
])
def test_p02_runner_refuses_explicit_snapshot_completion_conflicts(changes, capsys):
    configure("statistical_intraday_momentum")
    assessed = datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc)
    snapshot = MarketSnapshot(
        symbol="TEST", con_id=42, last=110., bid=109.99, ask=110.01,
        asof_utc=assessed, market_timestamp_utc=assessed, timestamp_source="LAST_TRADE", **changes,
    )
    intents = StrategyRunner().process(
        strategy_key="statistical_intraday_momentum",
        watchlist=[eligible_candidate(con_id=42), eligible_candidate(symbol="NEXT")],
        snapshots={"TEST": snapshot}, session_label="RTH", timestamp_utc=assessed.isoformat(),
        mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == ["NEXT"]
    assert "UNVERIFIED_SNAPSHOT_COMPLETION" in capsys.readouterr().out


@pytest.mark.parametrize(("feed", "returned", "confirmed", "admitted"), [
    ("UNKNOWN", "UNKNOWN", False, True),
    ("LIVE", "LIVE", True, True),
    ("UNKNOWN", "LIVE", True, True),
    ("DELAYED", "DELAYED", True, False),
    ("FROZEN", "FROZEN", True, False),
    ("LIVE", "LIVE", False, False),
    ("DELAYED", "LIVE", True, False),
    ("LIVE", "DELAYED", True, False),
    ("UNKNOWN", "UNKNOWN", True, False),
])
def test_p02_runner_honors_snapshot_feed_provenance(feed, returned, confirmed, admitted, capsys):
    configure("statistical_intraday_momentum")
    assessed = datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc)
    snapshot = MarketSnapshot(
        symbol="TEST", con_id=42, last=110., bid=109.99, ask=110.01,
        asof_utc=assessed, market_timestamp_utc=assessed, timestamp_source="LAST_TRADE",
        market_data_type=feed, returned_market_data_type=returned, market_data_type_confirmed=confirmed,
    )

    intents = StrategyRunner().process(
        strategy_key="statistical_intraday_momentum",
        watchlist=[eligible_candidate(con_id=42), eligible_candidate(symbol="NEXT")],
        snapshots={"TEST": snapshot}, session_label="RTH", timestamp_utc=assessed.isoformat(),
        mode=RunMode.SIM, session_phase="RTH_MID",
    )

    assert [intent.symbol for intent in intents] == (["TEST", "NEXT"] if admitted else ["NEXT"])
    if not admitted:
        assert "UNVERIFIED_SNAPSHOT_MARKET_DATA_TYPE" in capsys.readouterr().out


@pytest.mark.parametrize("native_evidence", [
    pytest.param({"market_data_type": "LIVE", "returned_market_data_type": "LIVE",
                  "market_data_type_confirmed": True}, id="confirmed-live"),
    pytest.param({"requested_market_data_type": "LIVE"}, id="requested-feed"),
    pytest.param({"snapshot_complete": True, "completion_reason": "snapshot_end",
                  "snapshot_completed_at_utc": "2026-11-13T16:30:00+00:00"}, id="completed-snapshot"),
    pytest.param({"request_id": 81}, id="native-request"),
    pytest.param({"completion_reason": "required_fields"}, id="early-required-fields"),
    pytest.param({"field_received_at_utc": {"last": "2026-11-13T16:30:00+00:00"}}, id="field-receipt"),
])
def test_p02_runner_cannot_substitute_native_receipts_for_the_last_trade_clock(native_evidence, capsys):
    configure("statistical_intraday_momentum")
    assessed = datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc)
    receipt = {"symbol": "TEST", "con_id": 42, "last": 110., "bid": 109.99, "ask": 110.01,
               "asof_utc": assessed, **native_evidence}
    runner = StrategyRunner()

    def observe(snapshot):
        return runner.process(
            strategy_key="statistical_intraday_momentum",
            watchlist=[eligible_candidate(con_id=42), eligible_candidate(symbol="NEXT")],
            snapshots={"TEST": snapshot}, session_label="RTH", timestamp_utc=assessed.isoformat(),
            mode=RunMode.SIM, session_phase="RTH_MID",
        )

    without_market_time = observe(MarketSnapshot(**receipt))
    assert [intent.symbol for intent in without_market_time] == ["NEXT"]
    assert "QUOTE_EVIDENCE_BLOCKED:MD_TIMESTAMP_UNKNOWN" in capsys.readouterr().out

    with_market_time = observe(MarketSnapshot(
        **receipt, market_timestamp_utc=assessed, timestamp_source="LAST_TRADE",
    ))
    assert [intent.symbol for intent in with_market_time] == ["TEST", "NEXT"]


@pytest.mark.parametrize("row_type", [dict, SimpleNamespace])
@pytest.mark.parametrize("flags", [["MD_STALE"], ["QUOTE_UNAVAILABLE"], True, ["MD_STALE", []]])
def test_p02_runner_retains_scanner_quote_integrity_refusal(row_type, flags, capsys):
    configure("statistical_intraday_momentum")
    bad = row_type(**eligible_candidate(symbol="BAD", con_id=42, data_integrity_flags=flags))
    clean = row_type(**eligible_candidate(symbol="GOOD", spread=.02, data_integrity_flags=[]))
    snapshot = MarketSnapshot(
        symbol="BAD", con_id=42, last=100., bid=99.99, ask=100.01,
        asof_utc=datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc),
    )

    intents = StrategyRunner().process(
        strategy_key="statistical_intraday_momentum", watchlist=[bad, clean],
        snapshots={"BAD": snapshot}, session_label="RTH",
        timestamp_utc="2026-11-13T16:30:00+00:00", mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in intents] == ["GOOD"]
    expected = (f"DATA_QUALITY_BLOCKED:{flags[0]}" if isinstance(flags, list) and len(flags) == 1
                else "INVALID_DATA_QUALITY_FLAGS")
    assert expected in capsys.readouterr().out


@pytest.mark.parametrize("symbol", [123, True, ["TEST"], "  "], ids=["integer", "bool", "list", "blank"])
def test_p02_runner_skips_a_malformed_symbol_before_snapshot_lookup(symbol):
    configure("statistical_intraday_momentum")
    result = StrategyRunner().process(
        strategy_key="statistical_intraday_momentum",
        watchlist=[eligible_candidate(symbol=symbol), eligible_candidate(symbol="NEXT")],
        snapshots={}, session_label="RTH", timestamp_utc="2026-11-13T16:30:00+00:00",
        mode=RunMode.SIM, session_phase="RTH_MID",
    )
    assert [intent.symbol for intent in result] == ["NEXT"]


@pytest.mark.parametrize(("timestamp", "admitted"), [
    ("unusable-clock", False),
    ("2026-11-13T16:30:00", False),
    ("2026-11-13", False),
    (123, False),
    ("0001-01-01T00:00:00+00:00", False),
    ("2026-11-13T16:30:00Z", True),
])
def test_p02_runner_refuses_an_invalid_explicit_dispatch_clock(timestamp, admitted):
    configure("statistical_intraday_momentum")
    result = StrategyRunner().process(
        strategy_key="statistical_intraday_momentum", watchlist=[eligible_candidate()],
        snapshots={}, session_label="RTH", timestamp_utc=timestamp, mode=RunMode.SIM,
        session_phase="RTH_MID",
    )
    assert bool(result) is admitted
