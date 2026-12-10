"""Deterministic production admission controls. No acquisition or natural claims."""
from collections import namedtuple
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from ibapi.client import EClient

from src.core.acquisition import acquisition_scope, cycle_cache
from src.config.config_resolver import get_config, set_config_overrides
from src.ibkr import market_data_client as md
from src.scanner import scanner_runner as scanner
from test_post_pr1090_market_data_authority import native, native_ticks, contract, client_for
from test_ross_stale_quote_boundary import context, thresholds

class Clock(datetime):
    value = None
    @classmethod
    def now(cls, tz=None):
        return cls.value

NOW = Clock(2026, 10, 26, 16, 41, 28, tzinfo=timezone.utc)

@pytest.fixture(autouse=True)
def clock(monkeypatch):
    from src.adapters.brokers.ibkr import ibkr_client
    from src.domain import quote_freshness
    monkeypatch.setattr(quote_freshness, "datetime", Clock)
    Clock.value = NOW
    for module in (md, scanner, ibkr_client):
        monkeypatch.setattr(module, 'datetime', Clock)
    return Clock


def install_ticks(native, monkeypatch, stamp):
    def send(self, req, *args):
        native_ticks(self, req)
        if stamp is None:
            self._ticker_by_req_id[req].lastTime = None
        else:
            self.tickString(req, 45, str(stamp.timestamp()))
    monkeypatch.setattr(EClient, 'reqMktData', send)
    monkeypatch.setattr(native, 'resolve_contract', lambda _: NS(contract=contract()))


def test_future_snapshot_is_rejected_and_retains_broker_time(native, monkeypatch):
    stamp = NOW + timedelta(microseconds=1)
    install_ticks(native, monkeypatch, stamp)
    result = client_for(native).snapshot_stock(contract())
    assert result.timestamp_utc == stamp.isoformat()
    assert 'MD_TIMESTAMP_FUTURE' in result.data_quality_flags
    assert result.snapshot_complete and result.returned_market_data_type == 'LIVE'
    assert not native._ticker_by_req_id


def test_native_snapshot_has_coherent_ross_request_receipts(native, monkeypatch):
    install_ticks(native, monkeypatch, NOW - timedelta(microseconds=1))
    snapshot = native.get_market_snapshot("AEMD")
    evidence = freshness.snapshot_quote_evidence(snapshot)

    assert evidence["snapshot_receipts"]["request_completed_at_utc"] == NOW.isoformat()
    assert evidence["snapshot_receipts"]["field.last"] == NOW.isoformat()
    assert freshness.evidence_rejection(evidence, now=NOW) is None
    assert native.snapshot_stock("AEMD").con_id == contract().conId


def test_ross_refuses_native_snapshot_from_a_different_resolved_contract(native, monkeypatch, tmp_path):
    from src.strategies import ross_momentum_strategy_v1 as runtime
    from test_pr1082_trigger_to_intent_terminal_semantics import _base_strategy, _watchlist_row

    market_time = NOW - timedelta(microseconds=1)
    install_ticks(native, monkeypatch, market_time)
    snapshot = native.get_market_snapshot("AEMD")
    row = dict(_watchlist_row(), symbol="AEMD", con_id=456,
               quote_evidence=freshness.quote_evidence(market_time, "LAST_TRADE"))
    strategy = _base_strategy(monkeypatch, tmp_path, state="ready")
    monkeypatch.setattr(runtime, "build_runtime_pattern_inputs",
                        lambda **_: pytest.fail("native quote for the other contract reached setup"))

    assert strategy.process_watchlist(watchlist=[row], snapshots={"AEMD": snapshot}, session_label="RTH_OPEN",
                                      timestamp_utc=NOW.isoformat(), mode=RunMode.READ_ONLY,
                                      session_phase="RTH_OPEN") == []
    assert snapshot.con_id == contract().conId
    outcome = strategy.last_symbol_terminal_outcomes["AEMD"]
    assert outcome["outcome"] == "DATA_BLOCKED" and outcome["reason"] == "FOREIGN_QUOTE_SECURITY"


def test_future_cache_insertion_and_reuse_are_not_permission(monkeypatch):
    client = client_for(NS())
    client.last_snapshot_debug = {}
    stamp = (NOW + timedelta(microseconds=1)).isoformat()
    sample = NS(timestamp_utc=stamp, timestamp_source='LAST_TRADE', data_quality_flags=[])
    calls = []
    monkeypatch.setattr(client, '_snapshot_stock_uncached', lambda _: calls.append(1) or sample)
    with acquisition_scope(lambda: False):
        first = client.snapshot_stock('FIXTURE')
        second = client.snapshot_stock('FIXTURE')
        assert first is second and calls == [1]
        assert 'MD_TIMESTAMP_FUTURE' in second.data_quality_flags
        assert second.timestamp_utc == stamp
        assert cycle_cache()  # Retained evidence is not a successful eligibility decision.


@pytest.mark.parametrize('gate', [scanner._evaluate_watchlist_gates, scanner._evaluate_focus_gates])
def test_future_scanner_handoff_cannot_select(gate, thresholds):
    row = context()
    row.update(data_quality_flags=[], quote_timestamp_utc=(NOW + timedelta(microseconds=1)).isoformat())
    assert gate(row, thresholds) == 'DROP_FUTURE_MARKET_DATA'
    assert not row['focus_eligible'] and not row['execution_eligible']

from copy import deepcopy
from dataclasses import replace
from src.domain import quote_freshness as freshness
from src.domain.market_snapshot import MarketSnapshot
from src.scanner.providers.ibkr_provider import IbkrScannerProvider
from src.config.runtime_config import RunMode


def cases():
    maximum = int(get_config('IBKR_SNAPSHOT_MAX_AGE_SECONDS'))
    return [('future', NOW + timedelta(microseconds=1), 'MD_TIMESTAMP_FUTURE'),
            ('zero', NOW, None), ('maximum', NOW - timedelta(seconds=maximum), None),
            ('stale', NOW - timedelta(seconds=maximum, microseconds=1), 'MD_STALE'),
            ('missing', None, 'MD_TIMESTAMP_UNKNOWN')]


@pytest.mark.parametrize('label,stamp,reason', cases())
@pytest.mark.parametrize('boundary', ['shared', 'native', 'snapshot', 'cache', 'watchlist', 'focus', 'handoff'])
def test_inclusive_boundaries_and_missing_authority(native, monkeypatch, clock, thresholds, label, stamp, reason, boundary):
    value = stamp.isoformat() if stamp is not None else None
    if boundary == 'shared':
        assert freshness.quote_time_rejection(value, 'LAST_TRADE', now=NOW) == reason
    elif boundary in {'native', 'snapshot'}:
        install_ticks(native, monkeypatch, stamp)
        result = native.get_market_snapshot('AEMD') if boundary == 'native' else client_for(native).snapshot_stock(contract())
        flags = result.data_quality_flags
        actual = result.market_timestamp_utc if boundary == 'native' else result.timestamp_utc
        assert actual == (stamp if boundary == 'native' else value)
        assert set(flags).intersection(freshness.TIME_REJECTIONS) == ({reason} if reason else set())
        assert not native._market_events and not native._ticker_by_req_id
    elif boundary == 'cache':
        client = client_for(NS())
        client.last_snapshot_debug = {}
        sample = NS(timestamp_utc=value, timestamp_source='LAST_TRADE', data_quality_flags=[])
        calls = []
        monkeypatch.setattr(client, '_snapshot_stock_uncached', lambda _: calls.append(1) or sample)
        with acquisition_scope(lambda: False):
            first = client.snapshot_stock('FIXTURE')
            second = client.snapshot_stock('FIXTURE')
            assert first is second and calls == [1]
            assert set(second.data_quality_flags).intersection(freshness.TIME_REJECTIONS) == ({reason} if reason else set())
            assert second.timestamp_utc == value
    elif boundary in {'watchlist', 'focus'}:
        row = context()
        row.update(data_quality_flags=[], quote_timestamp_utc=value)
        gate = scanner._evaluate_watchlist_gates if boundary == 'watchlist' else scanner._evaluate_focus_gates
        drops = {'MD_TIMESTAMP_FUTURE':'DROP_FUTURE_MARKET_DATA', 'MD_STALE':'DROP_STALE_MARKET_DATA',
                 'MD_TIMESTAMP_UNKNOWN':'DROP_UNKNOWN_MARKET_TIMESTAMP'}
        assert gate(row, thresholds) == (drops[reason] if reason else None)
        assert row['quote_timestamp_utc'] == value
    else:
        row = NS(symbol='FIXTURE', timestamp_utc=NOW.isoformat(), focus_eligible=True,
                 quote_evidence=freshness.quote_evidence(value, 'LAST_TRADE'))
        reasons = {}
        accepted = freshness.filter_quote_rows([row], stage='cached_focus', rejection_reasons=reasons)
        assert accepted == ([] if reason else [row])
        assert reasons == ({'FIXTURE':reason} if reason else {})


@pytest.mark.parametrize('stamp,source', [(NOW.isoformat(), 'UNKNOWN'), (NOW.isoformat(), 'LOCAL_RECEIPT'),
                                         (NOW.replace(tzinfo=None).isoformat(), 'LAST_TRADE'),
                                         ('malformed', 'LAST_TRADE')])
def test_untrusted_time_rejected_despite_current_receipt(stamp, source, thresholds):
    row = context()
    row.update(quote_timestamp_utc=stamp, quote_timestamp_source=source,
               quote_received_at_utc=NOW.isoformat(), data_quality_flags=[])
    assert scanner._evaluate_focus_gates(row, thresholds) == 'DROP_UNKNOWN_MARKET_TIMESTAMP'
    assert freshness.quote_time_rejection(stamp, source, now=NOW) == 'MD_TIMESTAMP_UNKNOWN'
    assert row['quote_timestamp_utc'] == stamp and row['quote_received_at_utc'] == NOW.isoformat()


def test_cache_reages_on_clock_regression_and_never_rehabilitates_rejected_evidence(monkeypatch, clock):
    client = client_for(NS()); client.last_snapshot_debug = {}
    sample = NS(timestamp_utc=NOW.isoformat(), timestamp_source='LAST_TRADE', data_quality_flags=[])
    calls = []
    monkeypatch.setattr(client, '_snapshot_stock_uncached', lambda _: calls.append(1) or sample)
    with acquisition_scope(lambda: False):
        assert client.snapshot_stock('FIXTURE').data_quality_flags == []
        clock.value = NOW - timedelta(microseconds=1)
        assert 'MD_TIMESTAMP_FUTURE' in client.snapshot_stock('FIXTURE').data_quality_flags
        clock.value = NOW + timedelta(seconds=1)
        retained = client.snapshot_stock('FIXTURE')
        assert 'MD_TIMESTAMP_FUTURE' in retained.data_quality_flags
        assert freshness.evidence_rejection(freshness.quote_evidence(retained.timestamp_utc, retained.timestamp_source, retained.data_quality_flags)) == 'MD_TIMESTAMP_FUTURE'
        clock.value = NOW + timedelta(seconds=int(get_config('IBKR_SNAPSHOT_MAX_AGE_SECONDS')), microseconds=1)
        assert 'MD_STALE' in client.snapshot_stock('FIXTURE').data_quality_flags
    assert calls == [1] and sample.timestamp_utc == NOW.isoformat()


def test_future_rejection_does_not_request_shortlist_refresh(thresholds):
    row = context()
    row.update(data_quality_flags=[], quote_timestamp_utc=(NOW + timedelta(microseconds=1)).isoformat())
    scanner._refresh_shortlisted_quote(row, NS(refresh_quote=lambda _: pytest.fail('future quote triggered acquisition')), 'RTH_OPEN', {})
    assert scanner._evaluate_focus_gates(row, thresholds) == 'DROP_FUTURE_MARKET_DATA'


def test_provider_and_candidate_handoff_retain_evidence_without_granting_permission(native, monkeypatch, thresholds, clock):
    from src.scanner.providers import ibkr_provider
    stamp = NOW + timedelta(microseconds=1)
    install_ticks(native, monkeypatch, stamp)
    provider = ibkr_provider.IbkrScannerProvider.__new__(ibkr_provider.IbkrScannerProvider)
    provider.market_data_client = client_for(native)
    monkeypatch.setattr(provider, '_qualified_contract_for_symbol', lambda _: contract())
    monkeypatch.setattr(provider, '_retain_qualified_company_name', lambda _: None)
    quote = provider.get_quote('AEMD')
    assert quote.timestamp_utc == stamp.isoformat() and quote.timestamp_source == 'LAST_TRADE'
    assert 'MD_TIMESTAMP_FUTURE' in quote.data_quality_flags
    row = context()
    row.update(scanner._quote_market_data_provenance(quote), data_quality_flags=list(quote.data_quality_flags))
    metric = scanner._candidate_from_context(row, {'ross_catalyst_valid':True}, thresholds,
                                            drop_reason=None, timestamp_utc=NOW.isoformat())
    assert metric.timestamp_utc == NOW.isoformat()  # Scan time is descriptive only.
    assert metric.quote_evidence['timestamp_utc'] == stamp.isoformat()
    assert freshness.filter_quote_rows([metric], stage='cached_focus') == []
    clock.value = NOW + timedelta(seconds=1)
    assert freshness.filter_quote_rows([metric], stage='setup_handoff') == []  # Sticky rejection.


@pytest.mark.parametrize('which', ['row', 'snapshot', 'missing', 'untrusted'])
def test_actual_ross_setup_rejects_before_pattern_acquisition(monkeypatch, tmp_path, which, capsys):
    from src.strategies import ross_momentum_strategy_v1 as runtime
    from test_pr1082_trigger_to_intent_terminal_semantics import _base_strategy, _watchlist_row, _snapshot
    strategy = _base_strategy(monkeypatch, tmp_path, state='ready')
    row = dict(_watchlist_row(), quote_evidence=freshness.quote_evidence(NOW.isoformat(), 'LAST_TRADE'))
    snapshot = replace(_snapshot(), asof_utc=NOW, market_timestamp_utc=NOW, timestamp_source='LAST_TRADE')
    if which == 'row':
        row['quote_evidence'] = freshness.quote_evidence((NOW + timedelta(microseconds=1)).isoformat(), 'LAST_TRADE')
    elif which == 'snapshot':
        snapshot = replace(snapshot, market_timestamp_utc=NOW + timedelta(microseconds=1))
    elif which == 'missing':
        row['quote_evidence'] = None
    else:
        snapshot = replace(snapshot, timestamp_source='UNKNOWN')
    monkeypatch.setattr(runtime, 'build_runtime_pattern_inputs', lambda **_: pytest.fail('invalid quote reached pattern acquisition'))
    result = strategy.process_watchlist(watchlist=[row], snapshots={'UPC':snapshot}, session_label='RTH_OPEN',
                                       timestamp_utc=NOW.isoformat(), mode=RunMode.READ_ONLY, session_phase='RTH_OPEN')
    assert result == []
    assert strategy.last_symbol_terminal_outcomes['UPC']['outcome'] == 'DATA_BLOCKED'
    assert ('MD_TIMESTAMP_FUTURE' if which in {'row','snapshot'} else 'MD_TIMESTAMP_UNKNOWN') in capsys.readouterr().out


@pytest.mark.parametrize("symbol, con_id, reason", [
    ("OTHER", 123, "FOREIGN_QUOTE_SYMBOL"),
    ("UPC", 456, "FOREIGN_QUOTE_SECURITY"),
    ("UPC", True, "UNVERIFIED_QUOTE_SECURITY"),
])
def test_ross_setup_refuses_foreign_snapshot_before_pattern_acquisition(monkeypatch, tmp_path, symbol, con_id, reason):
    from src.strategies import ross_momentum_strategy_v1 as runtime
    from test_pr1082_trigger_to_intent_terminal_semantics import _base_strategy, _watchlist_row, _snapshot

    strategy = _base_strategy(monkeypatch, tmp_path, state="ready")
    row = dict(_watchlist_row(), con_id=123, quote_evidence=freshness.quote_evidence(NOW, "LAST_TRADE"))
    snapshot = replace(_snapshot(), symbol=symbol, con_id=con_id, asof_utc=NOW, market_timestamp_utc=NOW,
                       timestamp_source="LAST_TRADE")
    monkeypatch.setattr(runtime, "build_runtime_pattern_inputs", lambda **_: pytest.fail("foreign quote reached setup"))

    assert strategy.process_watchlist(watchlist=[row], snapshots={"UPC": snapshot}, session_label="RTH_OPEN",
                                      timestamp_utc=NOW.isoformat(), mode=RunMode.READ_ONLY,
                                      session_phase="RTH_OPEN") == []
    outcome = strategy.last_symbol_terminal_outcomes["UPC"]
    assert outcome["outcome"] == "DATA_BLOCKED" and outcome["reason"] == reason


@pytest.mark.parametrize("market_time", [NOW, NOW - timedelta(seconds=1)])
def test_ross_setup_keeps_matching_snapshot_eligible_for_pattern_acquisition(monkeypatch, tmp_path, market_time):
    from src.strategies import ross_momentum_strategy_v1 as runtime
    from test_pr1082_trigger_to_intent_terminal_semantics import _base_strategy, _watchlist_row, _snapshot

    strategy = _base_strategy(monkeypatch, tmp_path, state="ready")
    row = dict(_watchlist_row(), con_id=123, quote_evidence=freshness.quote_evidence(NOW, "LAST_TRADE"))
    snapshot = replace(_snapshot(), con_id=123, asof_utc=NOW, market_timestamp_utc=market_time,
                       timestamp_source="LAST_TRADE")
    received = []

    def capture(**kwargs):
        received.append(kwargs["snapshot"])
        return None, ["synthetic_test_no_pattern_data"]

    monkeypatch.setattr(runtime, "build_runtime_pattern_inputs", capture)
    assert strategy.process_watchlist(watchlist=[row], snapshots={"UPC": snapshot}, session_label="RTH_OPEN",
                                      timestamp_utc=(NOW - timedelta(seconds=2)).isoformat(), mode=RunMode.READ_ONLY,
                                      session_phase="RTH_OPEN") == []
    assert received == [snapshot]


@pytest.mark.parametrize("asof, reason", [
    (NOW + timedelta(microseconds=1), "MD_SNAPSHOT_ASOF_FUTURE"),
    (NOW - timedelta(microseconds=1), "MD_SNAPSHOT_ASOF_BEFORE_TRADE"),
    (NOW.replace(tzinfo=None), "MD_SNAPSHOT_ASOF_UNKNOWN"),
])
def test_ross_setup_refuses_inconsistent_snapshot_acquisition(monkeypatch, tmp_path, asof, reason):
    from src.strategies import ross_momentum_strategy_v1 as runtime
    from test_pr1082_trigger_to_intent_terminal_semantics import _base_strategy, _watchlist_row, _snapshot

    strategy = _base_strategy(monkeypatch, tmp_path, state="ready")
    row = dict(_watchlist_row(), quote_evidence=freshness.quote_evidence(NOW, "LAST_TRADE"))
    snapshot = replace(_snapshot(), asof_utc=asof, market_timestamp_utc=NOW, timestamp_source="LAST_TRADE")
    monkeypatch.setattr(runtime, "build_runtime_pattern_inputs",
                        lambda **_: pytest.fail("inconsistent acquisition reached setup"))

    assert strategy.process_watchlist(watchlist=[row], snapshots={"UPC": snapshot}, session_label="RTH_OPEN",
                                      timestamp_utc=NOW.isoformat(), mode=RunMode.READ_ONLY,
                                      session_phase="RTH_OPEN") == []
    outcome = strategy.last_symbol_terminal_outcomes["UPC"]
    assert outcome["outcome"] == "DATA_BLOCKED" and outcome["reason"] == reason


@pytest.mark.parametrize("snake_id, camel_id, reason", [
    (123, 456, "CONFLICTING_QUOTE_SECURITY"),
    (456, 123, "CONFLICTING_QUOTE_SECURITY"),
    (None, 456, "FOREIGN_QUOTE_SECURITY"),
    (123, True, "UNVERIFIED_QUOTE_SECURITY"),
])
def test_ross_setup_rejects_conflicting_contract_aliases(monkeypatch, tmp_path, snake_id, camel_id, reason):
    from src.strategies import ross_momentum_strategy_v1 as runtime
    from test_pr1082_trigger_to_intent_terminal_semantics import _base_strategy, _watchlist_row, _snapshot

    strategy = _base_strategy(monkeypatch, tmp_path, state="ready")
    row = dict(_watchlist_row(), con_id=snake_id, conId=camel_id,
               quote_evidence=freshness.quote_evidence(NOW, "LAST_TRADE"))
    snapshot = replace(_snapshot(), con_id=123, asof_utc=NOW, market_timestamp_utc=NOW, timestamp_source="LAST_TRADE")
    monkeypatch.setattr(runtime, "build_runtime_pattern_inputs",
                        lambda **_: pytest.fail("ambiguous contract identity reached setup"))

    assert strategy.process_watchlist(watchlist=[row], snapshots={"UPC": snapshot}, session_label="RTH_OPEN",
                                      timestamp_utc=NOW.isoformat(), mode=RunMode.READ_ONLY,
                                      session_phase="RTH_OPEN") == []
    outcome = strategy.last_symbol_terminal_outcomes["UPC"]
    assert outcome["outcome"] == "DATA_BLOCKED" and outcome["reason"] == reason


@pytest.mark.parametrize("snake_id, camel_id", [(123, 123), (123, None), (None, 123)])
def test_ross_setup_and_bull_flag_composition_use_the_same_contract(monkeypatch, tmp_path, snake_id, camel_id):
    from test_pr1082_trigger_to_intent_terminal_semantics import _base_strategy, _watchlist_row, _snapshot

    strategy = _base_strategy(monkeypatch, tmp_path, state="ready")
    row = dict(_watchlist_row(), con_id=snake_id, conId=camel_id,
               quote_evidence=freshness.quote_evidence(NOW, "LAST_TRADE"))
    snapshot = replace(_snapshot(), con_id=123, asof_utc=NOW, market_timestamp_utc=NOW, timestamp_source="LAST_TRADE")
    composed_security_ids = []

    def compose_bull_flag(_pattern, _inputs, *, security_id, **_kwargs):
        composed_security_ids.append(security_id)

    def record_registry_handoff(inputs, *, trace_context, **_kwargs):
        trace_context["bull_flag_composer"](None, inputs)
        return []

    strategy.relationship_manager = NS(compose_bull_flag=compose_bull_flag)
    monkeypatch.setattr(strategy._pattern_registry, "run", record_registry_handoff)

    strategy.process_watchlist(watchlist=[row], snapshots={"UPC": snapshot}, session_label="RTH_OPEN",
                               timestamp_utc=NOW.isoformat(), mode=RunMode.READ_ONLY, session_phase="RTH_OPEN")
    assert composed_security_ids == ["conId:123"]


@pytest.mark.parametrize('alias', ['RossMomentumStrategyV1', 'ross_momentum', 'RossMomentumStrategy'])
@pytest.mark.parametrize('mode', ['READ_ONLY', 'PAPER', 'LIVE'])
def test_risk_future_rejection_precedes_force_execute(alias, mode):
    from src.models.data_models import TradeIntent
    from src.risk.risk_engine import RiskEngine
    from src.core.stop_controller import StopController
    set_config_overrides({'RUN_MODE':mode, 'EXECUTION_ENABLED':True})
    try:
        intent = TradeIntent(symbol='FIXTURE', direction='LONG', strategy_name=alias, confidence=.9,
                             rationale='offline', decision_id='offline-artifact',
                             quote_evidence={'selection':freshness.quote_evidence((NOW + timedelta(microseconds=1)).isoformat(), 'LAST_TRADE'), 'snapshot':None})
        intent.force_execute = True
        decision = RiskEngine(stop_controller=StopController()).evaluate_trade_intent(intent)
        assert not decision.allowed and decision.execution_blocked
        assert decision.reason_code == 'MD_TIMESTAMP_FUTURE'
        assert intent.quote_evidence['selection']['timestamp_utc'] == (NOW + timedelta(microseconds=1)).isoformat()
    finally:
        set_config_overrides(None)


@pytest.mark.parametrize('delay_stage', ['none', 'before_decision', 'before_emission'])
def test_real_ross_valid_flow_reages_during_pattern_and_decision_work(monkeypatch, tmp_path, clock, delay_stage):
    import test_pr1082_trigger_to_intent_terminal_semantics as runtime_fixture
    from src.strategies.ross_momentum.patterns import pattern_trace

    # Imported helpers do not inherit their module's autouse clock fixture.
    # Keep bars and their observation on this quote clock so wall time cannot
    # make the execution stream expire before the intended quote checkpoint.
    monkeypatch.setattr(runtime_fixture, 'datetime', clock)
    monkeypatch.setattr(pattern_trace, 'datetime', clock)
    from test_pr1082_trigger_to_intent_terminal_semantics import _base_strategy, _watchlist_row, _snapshot
    strategy = _base_strategy(monkeypatch, tmp_path, state='ready')
    from test_pr1082_trigger_to_intent_terminal_semantics import FakeRegistry, _detected_three
    strategy._pattern_registry = FakeRegistry([_detected_three('ready')])
    row = _watchlist_row()
    snapshot = _snapshot()
    original_time = row['quote_evidence']['timestamp_utc']
    if delay_stage == 'before_decision':
        run = strategy._pattern_registry.run
        def delayed(*args, **kwargs):
            result = run(*args, **kwargs)
            clock.value += timedelta(seconds=int(get_config('IBKR_SNAPSHOT_MAX_AGE_SECONDS')), microseconds=1)
            return result
        monkeypatch.setattr(strategy._pattern_registry, 'run', delayed)
    elif delay_stage == 'before_emission':
        compute = strategy._decision_engine.compute_decision
        def delayed(*args, **kwargs):
            result = compute(*args, **kwargs)
            clock.value += timedelta(seconds=int(get_config('IBKR_SNAPSHOT_MAX_AGE_SECONDS')), microseconds=1)
            return result
        monkeypatch.setattr(strategy._decision_engine, 'compute_decision', delayed)
    intents = strategy.process_watchlist(watchlist=[row], snapshots={'UPC':snapshot}, session_label='RTH_OPEN',
                                        timestamp_utc=NOW.isoformat(), mode=RunMode.READ_ONLY, session_phase='RTH_OPEN')
    if delay_stage == 'none':
        assert len(intents) == 1, strategy.last_symbol_terminal_outcomes
        assert intents[0].quote_evidence['selection']['timestamp_utc'] == original_time
        assert intents[0].quote_evidence['snapshot']['timestamp_utc'] == snapshot.market_timestamp_utc.isoformat()
        assert freshness.ross_intent_quote_rejection(intents[0], RunMode.READ_ONLY) is None
        clock.value += timedelta(seconds=int(get_config('IBKR_SNAPSHOT_MAX_AGE_SECONDS')), microseconds=1)
        assert freshness.ross_intent_quote_rejection(intents[0], RunMode.READ_ONLY) == 'MD_STALE'
    else:
        assert intents == []
        assert strategy.last_symbol_terminal_outcomes['UPC']['reason'] == 'MD_STALE'
        assert strategy.last_symbol_terminal_outcomes['UPC']['terminal_stage'] == ('decision_quote' if delay_stage == 'before_decision' else 'intent_quote')
    assert row['quote_evidence']['timestamp_utc'] == original_time


@pytest.mark.parametrize("boundary", ["decision_quote", "intent_quote", "risk_handoff"])
def test_ross_rechecks_snapshot_acquisition_after_the_clock_moves_back(monkeypatch, tmp_path, clock, boundary):
    import test_pr1082_trigger_to_intent_terminal_semantics as fixture
    from src.strategies.ross_momentum.patterns import pattern_trace

    monkeypatch.setattr(fixture, "datetime", clock)
    monkeypatch.setattr(pattern_trace, "datetime", clock)
    strategy = fixture._base_strategy(monkeypatch, tmp_path, state="ready")
    strategy._pattern_registry = fixture.FakeRegistry([fixture._detected_three("ready")])
    market_time = NOW - timedelta(seconds=1)
    row = dict(fixture._watchlist_row(), quote_evidence=freshness.quote_evidence(market_time, "LAST_TRADE"))
    snapshot = replace(fixture._snapshot(), market_timestamp_utc=market_time, asof_utc=NOW)

    def rewind_after(call):
        def run(*args, **kwargs):
            result = call(*args, **kwargs)
            clock.value = NOW - timedelta(microseconds=1)
            return result
        return run

    if boundary == "decision_quote":
        registry = strategy._pattern_registry
        monkeypatch.setattr(registry, "run", rewind_after(registry.run))
    elif boundary == "intent_quote":
        decision = strategy._decision_engine
        monkeypatch.setattr(decision, "compute_decision", rewind_after(decision.compute_decision))

    intents = strategy.process_watchlist(watchlist=[row], snapshots={"UPC": snapshot}, session_label="RTH_OPEN",
                                        timestamp_utc=NOW.isoformat(), mode=RunMode.READ_ONLY, session_phase="RTH_OPEN")
    if boundary == "risk_handoff":
        assert len(intents) == 1
        assert intents[0].quote_evidence["snapshot"]["snapshot_asof_utc"] == NOW.isoformat()
        clock.value = NOW - timedelta(microseconds=1)
        assert freshness.ross_intent_quote_rejection(intents[0], RunMode.READ_ONLY) == "MD_SNAPSHOT_ASOF_FUTURE"
    else:
        assert not intents
        outcome = strategy.last_symbol_terminal_outcomes["UPC"]
        assert outcome["terminal_stage"] == boundary and outcome["reason"] == "MD_SNAPSHOT_ASOF_FUTURE"


@pytest.mark.parametrize("receipt_overrides", [
    pytest.param({"request_started_at_utc": (NOW - timedelta(seconds=2)).isoformat(),
                  "request_completed_at_utc": (NOW - timedelta(seconds=1, microseconds=1)).isoformat()},
                 id="trade-after-request-completion"),
    {"request_started_at_utc": (NOW + timedelta(microseconds=1)).isoformat()},
    {"request_started_at_utc": NOW.isoformat()},
    {"request_completed_at_utc": (NOW + timedelta(microseconds=1)).isoformat()},
    {"snapshot_completed_at_utc": NOW.isoformat()},
    {"received_at_utc": NOW},
    {"market_data_type_received_at_utc": NOW - timedelta(seconds=2)},
    {"field_received_at_utc": {"last": NOW.isoformat()}},
    {"field_received_at_utc": {"bid": "invalid"}},
    {"field_received_at_utc": ["invalid"]},
    {"request_completed_at_utc": None, "received_at_utc": NOW + timedelta(microseconds=1)},
])
def test_ross_snapshot_refuses_contradictory_request_receipts(monkeypatch, tmp_path, receipt_overrides):
    from src.strategies import ross_momentum_strategy_v1 as runtime
    from test_pr1082_trigger_to_intent_terminal_semantics import _base_strategy, _watchlist_row, _snapshot

    strategy = _base_strategy(monkeypatch, tmp_path, state="ready")
    market_time = NOW - timedelta(seconds=1)
    row = dict(_watchlist_row(), quote_evidence=freshness.quote_evidence(market_time, "LAST_TRADE"))
    receipts = {
        "request_started_at_utc": market_time.isoformat(),
        "request_completed_at_utc": (NOW - timedelta(microseconds=1)).isoformat(),
        **receipt_overrides,
    }
    snapshot = replace(_snapshot(), asof_utc=NOW, market_timestamp_utc=market_time, **receipts)
    monkeypatch.setattr(runtime, "build_runtime_pattern_inputs",
                        lambda **_: pytest.fail("contradictory quote receipts reached pattern acquisition"))

    assert strategy.process_watchlist(watchlist=[row], snapshots={"UPC": snapshot}, session_label="RTH_OPEN",
                                      timestamp_utc=NOW.isoformat(), mode=RunMode.READ_ONLY,
                                      session_phase="RTH_OPEN") == []
    outcome = strategy.last_symbol_terminal_outcomes["UPC"]
    assert outcome["outcome"] == "DATA_BLOCKED"
    assert outcome["reason"] == "MD_SNAPSHOT_RECEIPT_CHRONOLOGY"


def test_ross_valid_request_receipts_reach_intent_and_remain_verifiable(monkeypatch, tmp_path, clock):
    import test_pr1082_trigger_to_intent_terminal_semantics as fixture
    from src.strategies.ross_momentum.patterns import pattern_trace

    monkeypatch.setattr(fixture, "datetime", clock)
    monkeypatch.setattr(pattern_trace, "datetime", clock)
    strategy = fixture._base_strategy(monkeypatch, tmp_path, state="ready")
    strategy._pattern_registry = fixture.FakeRegistry([fixture._detected_three("ready")])
    market_time = NOW - timedelta(seconds=1)
    row = dict(fixture._watchlist_row(), quote_evidence=freshness.quote_evidence(market_time, "LAST_TRADE"))
    snapshot = replace(
        fixture._snapshot(), asof_utc=NOW, market_timestamp_utc=market_time,
        request_started_at_utc=market_time.isoformat(), request_completed_at_utc=NOW.isoformat(),
        received_at_utc=NOW, market_data_type_received_at_utc=market_time,
        snapshot_completed_at_utc=NOW.isoformat(), field_received_at_utc={"last": NOW.isoformat()},
    )

    intents = strategy.process_watchlist(watchlist=[row], snapshots={"UPC": snapshot}, session_label="RTH_OPEN",
                                        timestamp_utc=NOW.isoformat(), mode=RunMode.READ_ONLY,
                                        session_phase="RTH_OPEN")
    assert len(intents) == 1, strategy.last_symbol_terminal_outcomes
    assert freshness.ross_intent_quote_rejection(intents[0], RunMode.READ_ONLY) is None
    receipts = intents[0].quote_evidence["snapshot"]["snapshot_receipts"]
    assert receipts["received_at_utc"] == NOW.isoformat()
    receipts["field.last"] = (NOW + timedelta(microseconds=1)).isoformat()
    assert freshness.ross_intent_quote_rejection(intents[0], RunMode.READ_ONLY) == "MD_SNAPSHOT_RECEIPT_CHRONOLOGY"


def test_actual_orchestrator_cannot_force_approve_future_intent(monkeypatch, clock, capsys):
    from test_pr1082_rth_watchlist_continuity import _row, _payload, _install_runtime_harness, _trade_intent
    row = _row('FIXTURE', catalyst=True)
    orchestrator, _, _ = _install_runtime_harness(monkeypatch, [_payload([row], focus=[row])])
    # Keep this READ_ONLY integration control offline even if another policy vetoes.
    intent = _trade_intent('FIXTURE')
    intent.quote_evidence['selection']['timestamp_utc'] = (NOW + timedelta(microseconds=1)).isoformat()
    orchestrator.strategy_runner.process = lambda **kwargs: [intent]
    orchestrator.portfolio_arbitrator.select_trades = lambda intents, _: intents
    def forbidden(*args, **kwargs):
        raise AssertionError('Future quote cannot reach artifact creation or actual risk')
    monkeypatch.setattr(orchestrator.risk_engine, 'evaluate_trade_intent', forbidden)
    monkeypatch.setattr('src.core.orchestrator.build_decision_artifact', forbidden)
    assert get_config('FORCE_RISK_APPROVAL_FOR_TRADE_READY') is True
    assert orchestrator.run_once() is True
    out = capsys.readouterr().out
    assert '[ROSS][QUOTE][INTENT_REJECT] stage=risk_handoff symbol=FIXTURE reason=MD_TIMESTAMP_FUTURE' in out
    assert '[RISK][OVERRIDE] symbol=FIXTURE' not in out
    # A quote handoff veto is retained in the audit, never counted as an
    # actual RiskDecision. Core must not mint an artifact or call risk here.
    assert '[PIPELINE][RISK_INPUT] intents_count=0' in out
    assert '[PIPELINE][RISK_OUTPUT] approved_count=0 blocked_count=0' in out
    assert '[RISK][DECISION]' not in out
    assert intent.decision_id is None



def test_actual_cached_focus_revalidates_without_rescan(monkeypatch, clock, capsys):
    from test_pr1082_rth_watchlist_continuity import _row, _payload, _install_runtime_harness, _cadence
    # This control owns an already-acquired immutable broker fact, rather than
    # asking the synthetic scanner to acquire one at its first handoff.
    row = _row('FIXTURE', catalyst=True, quote_factory=None)
    row.quote_evidence = freshness.quote_evidence(NOW, 'LAST_TRADE')
    original = deepcopy(row.quote_evidence)
    orchestrator, scanned, processed = _install_runtime_harness(monkeypatch, [_payload([row], focus=[row])])
    assert orchestrator.run_once() is True
    assert processed == [['FIXTURE']]
    # TopN/list cache remains current; the broker quote independently ages out.
    clock.value += timedelta(seconds=int(get_config('IBKR_SNAPSHOT_MAX_AGE_SECONDS')), microseconds=1)
    assert orchestrator.run_once() is True
    assert len(scanned) == 1 and processed == [['FIXTURE']]
    assert _cadence(orchestrator).focus.symbols == []
    assert row.quote_evidence == original
    assert 'stage=cached_focus symbol=FIXTURE reason=MD_STALE' in capsys.readouterr().out


@pytest.mark.parametrize('which,expected', [('current', True), ('future', False), ('missing', False), ('local', False)])
def test_explicit_manual_choice_still_requires_broker_quote(which, expected):
    row = NS(symbol='MANUAL', watchlist_source='MANUAL_FOCUS', quote_evidence=None)
    stamp = NOW + timedelta(microseconds=1) if which == 'future' else NOW
    snapshot = MarketSnapshot(symbol='MANUAL', bid=5., ask=5.01, last=5., asof_utc=NOW,
                              market_timestamp_utc=stamp if which != 'missing' else None,
                              timestamp_source='LOCAL_RECEIPT' if which == 'local' else 'LAST_TRADE')
    accepted = freshness.filter_quote_rows([row], snapshots={'MANUAL':snapshot}, stage='setup_handoff')
    assert bool(accepted) is expected
    assert row.quote_evidence is None  # Original user-selected row is not rewritten.
    if expected:
        assert accepted[0].quote_evidence['timestamp_utc'] == stamp.isoformat()
        assert accepted[0].watchlist_source == row.watchlist_source


def test_actual_risk_handoff_reages_emitted_intent_after_arbitration(monkeypatch, clock, capsys):
    from test_pr1082_rth_watchlist_continuity import _row, _payload, _install_runtime_harness, _trade_intent, _terminal_payload
    row = _row('FIXTURE', catalyst=True)
    core, _, _ = _install_runtime_harness(monkeypatch, [_payload([row], focus=[row])])
    intent = _trade_intent('FIXTURE')
    ross = next(s for s in core.strategy_runner.strategies if s.name == 'RossMomentumStrategyV1')
    def process(**kwargs):
        ross.last_evaluated_symbols = ['FIXTURE']
        ross.last_symbol_terminal_outcomes = {'FIXTURE': _terminal_payload('FIXTURE', kwargs['timestamp_utc'],
            outcome='INTENT_CREATED', reason='intent_created', trigger_ready_now=True, intent_emitted=True, terminal_stage='intent')}
        return [intent]
    core.strategy_runner.process = process
    gate = core._apply_position_truth_entry_guard
    def delayed(intents, verdict):
        result = gate(intents, verdict)
        clock.value += timedelta(seconds=int(get_config('IBKR_SNAPSHOT_MAX_AGE_SECONDS')), microseconds=1)
        return result
    monkeypatch.setattr(core, '_apply_position_truth_entry_guard', delayed)
    def forbidden(*args, **kwargs):
        raise AssertionError('Expired quote cannot reach artifact creation or actual risk')
    monkeypatch.setattr(core.risk_engine, 'evaluate_trade_intent', forbidden)
    monkeypatch.setattr('src.core.orchestrator.build_decision_artifact', forbidden)
    assert core.run_once() is True
    out = capsys.readouterr().out
    assert 'stage=risk_handoff symbol=FIXTURE reason=MD_STALE' in out
    # A quote handoff veto is retained in the audit, never counted as an
    # actual RiskDecision. Core must not mint an artifact or call risk here.
    assert '[PIPELINE][RISK_INPUT] intents_count=0' in out
    assert '[PIPELINE][RISK_OUTPUT] approved_count=0 blocked_count=0' in out
    assert '[RISK][DECISION]' not in out
    assert intent.decision_id is None
    assert 'PIPELINE_BREAK_SETUP_TO_INTENT' not in out
    assert "'RISK_BLOCKED': 1" in out
    assert intent.quote_evidence['selection']['timestamp_utc'] == NOW.isoformat()


@pytest.mark.parametrize('label,stamp,reason', cases())
def test_risk_revalidation_keeps_inclusive_bounds_and_readonly(label, stamp, reason):
    # These are eligibility assertions, never permission to submit an order.
    from src.models.data_models import TradeIntent
    from src.risk.risk_engine import RiskEngine
    from src.core.stop_controller import StopController
    set_config_overrides({'RUN_MODE':'READ_ONLY', 'EXECUTION_ENABLED':False})
    try:
        intent = TradeIntent(symbol='FIXTURE', direction='LONG', strategy_name='RossMomentumStrategyV1', confidence=.9,
                             rationale='offline', decision_id='offline', quote_evidence={
                                 'selection':freshness.quote_evidence(stamp.isoformat() if stamp is not None else None, 'LAST_TRADE'), 'snapshot':None})
        decision = RiskEngine(stop_controller=StopController()).evaluate_trade_intent(intent)
        if reason:
            assert decision.reason_code == reason
        else:
            assert decision.reason_code not in freshness.TIME_REJECTIONS
        assert not decision.allowed  # READ_ONLY remains a separate restriction.
    finally:
        set_config_overrides(None)


def test_local_receipt_only_native_snapshot_never_becomes_broker_time(native, monkeypatch):
    install_ticks(native, monkeypatch, None)
    send = EClient.reqMktData
    def local_only(self, req, *args):
        send(self, req, *args)
        self._ticker_by_req_id[req].time = NOW
        self._ticker_by_req_id[req].receivedAt = NOW
    monkeypatch.setattr(EClient, 'reqMktData', local_only)
    snapshot = native.get_market_snapshot('AEMD')
    assert snapshot.market_timestamp_utc is None
    assert snapshot.timestamp_source == 'UNKNOWN'
    assert 'MD_TIMESTAMP_UNKNOWN' in snapshot.data_quality_flags
    assert snapshot.received_at_utc == NOW


def test_explicit_future_rejection_flag_cannot_be_bypassed_by_current_time():
    intent = NS(strategy_name='ross_momentum', quote_evidence={
        'selection':freshness.quote_evidence(NOW.isoformat(), 'LAST_TRADE'), 'snapshot':None},
        data_quality_flags=['MD_TIMESTAMP_FUTURE'])
    assert freshness.ross_intent_quote_rejection(intent, RunMode.PAPER) == 'MD_TIMESTAMP_FUTURE'


@pytest.mark.parametrize("flags", [True, 0, "NO_REJECTION", {"NO_REJECTION": True}, [False]])
def test_malformed_retained_flags_refuse_row_without_blocking_good_candidate(flags):
    valid = freshness.quote_evidence(NOW.isoformat(), "LAST_TRADE")
    malformed = NS(symbol="BAD", quote_evidence=dict(valid, rejection_flags=flags))
    good = NS(symbol="GOOD", quote_evidence=valid)
    reasons = {}

    assert freshness.filter_quote_rows([malformed, good], stage="setup_handoff", rejection_reasons=reasons) == [good]
    assert reasons == {"BAD": "MD_TIMESTAMP_UNKNOWN"}


@pytest.mark.parametrize("flags", [True, 0, "NO_REJECTION", {"NO_REJECTION": True}, [False]])
def test_ross_intent_and_snapshot_refuse_malformed_quality_flags(flags):
    valid = freshness.quote_evidence(NOW.isoformat(), "LAST_TRADE")
    intent = NS(symbol="BAD", strategy_name="ross_momentum", data_quality_flags=flags,
                quote_evidence={"selection": valid, "snapshot": None})

    assert freshness.ross_intent_quote_rejection(intent, RunMode.PAPER) == "MD_TIMESTAMP_UNKNOWN"
    snapshot = freshness.quote_evidence(NOW.isoformat(), "LAST_TRADE", flags)
    assert freshness.evidence_rejection(snapshot) == "MD_TIMESTAMP_UNKNOWN"


def test_clock_advancement_during_native_acquisition_is_not_future(native, monkeypatch, clock):
    # Synthetic causal check: broker trade is later than request start, earlier
    # than acquisition completion. The current owner must use its later clock.
    stamp = NOW + timedelta(seconds=2)
    def send(self, req, *args):
        native_ticks(self, req)
        self.tickString(req, 45, str(stamp.timestamp()))
        clock.value = NOW + timedelta(seconds=3)
    monkeypatch.setattr(EClient, 'reqMktData', send)
    monkeypatch.setattr(native, 'resolve_contract', lambda _: NS(contract=contract()))
    result = client_for(native).snapshot_stock('FIXTURE')
    assert result.timestamp_utc == stamp.isoformat()
    assert not set(result.data_quality_flags) & {'MD_TIMESTAMP_FUTURE','MD_STALE','MD_TIMESTAMP_UNKNOWN'}


def test_shortlist_reports_retained_future_separately_from_current_time(monkeypatch, thresholds, clock, capsys):
    row = context()
    row.update(data_quality_flags=['MD_TIMESTAMP_FUTURE'], quote_timestamp_utc=NOW.isoformat(),
               quote_timestamp_source='LAST_TRADE')
    clock.value = NOW + timedelta(seconds=1)
    # A future rejection really observed earlier remains a veto as time advances.
    out = scanner._refresh_provisional_shortlist([row], NS(refresh_quote=lambda _:pytest.fail('historical future retried')),
        'RTH_OPEN', {}, 1, thresholds, {})
    assert out == []
    log = capsys.readouterr().out
    assert 'reason=DROP_FUTURE_MARKET_DATA current_time_rejection=None' in log
    assert "retained_time_rejections=['MD_TIMESTAMP_FUTURE']" in log
    assert row['data_quality_flags'] == ['MD_TIMESTAMP_FUTURE']


@pytest.mark.parametrize('lead',[.266,.342,.842])
@pytest.mark.parametrize('wire_form',['integer','fractional'])
def test_first_future_origin_retains_numeric_callback_and_assessor(native,monkeypatch,clock,capsys,lead,wire_form):
    import src.ibkr.quote_diagnostics as diagnostics
    monkeypatch.setattr(diagnostics,'datetime',Clock)
    assessed=NOW if wire_form=='fractional' else NOW+timedelta(seconds=1-lead)
    stamp=assessed+timedelta(seconds=lead)
    clock.value=assessed
    raw=str(stamp.timestamp()) if wire_form=='fractional' else str(int(stamp.timestamp()))
    def send(self,req,*args):
        native_ticks(self,req)
        self.tickString(req,45,raw)
    monkeypatch.setattr(EClient,'reqMktData',send)
    monkeypatch.setattr(native,'resolve_contract',lambda _:NS(contract=contract()))
    client=client_for(native)
    result=client.snapshot_stock(contract())
    assert 'MD_TIMESTAMP_FUTURE' in result.data_quality_flags
    row=native._quote_trace.requests[result.request_id]
    first=row['first_time_rejection']
    assert first['assessor']=='MarketDataClient._snapshot_stock_uncached'
    assert first['assessed_at_utc']==assessed.isoformat()
    assert first['timestamp_input']=={'raw_input':raw,'decoded_utc':stamp.isoformat(),
        'callback_utc':assessed.isoformat(),'tick_type':45}
    assert first['request_completed_at_utc']==assessed.isoformat()
    assert row['time_assessments']['MD_TIMESTAMP_FUTURE']==first
    assert result.snapshot_attempts[0]['timestamp_input']==first['timestamp_input']
    clock.value=NOW+timedelta(seconds=30)
    from src.ibkr.quote_diagnostics import record_time_assessment
    record_time_assessment(native,result.request_id,timestamp=stamp,source='LAST_TRADE',
        assessed_at=clock.value,reason='MD_STALE',assessor='later.synthetic')
    assert row['first_time_rejection']==first and first['assessed_at_utc']==assessed.isoformat()
    assert 'MD_STALE' in row['time_assessments']
    assert not native._active_market_req_ids


@pytest.mark.parametrize('flagged',[False,True])
def test_class_only_refresh_valueerror_is_reproduced_without_inventing_aimd_cause(monkeypatch,thresholds,clock,capsys,flagged):
    row=context();row['symbol']='AIMD'
    row['quote_timestamp_utc']=(NOW-timedelta(seconds=90)).isoformat()
    quote=NS(symbol='AIMD',timestamp_utc=(NOW+timedelta(seconds=.342)).isoformat(),
        timestamp_source='LAST_TRADE',data_quality_flags=['MD_TIMESTAMP_FUTURE'] if flagged else [],request_id=964)
    scanner._refresh_shortlisted_quote(row,NS(refresh_quote=lambda _:quote),'RTH_MID',{})
    log=capsys.readouterr().out
    stage='REFRESH_UNAVAILABLE_FLAGS' if flagged else 'REFRESH_FUTURE_TIMESTAMP'
    assert f'status=failed error=ValueError stage={stage} request_id=964' in log
    assert row['quote_timestamp_utc']==(NOW-timedelta(seconds=90)).isoformat()
    assert scanner._stale_market_data_drop(row)=='DROP_STALE_MARKET_DATA'
    assert scanner._quote_assessment_delay({'snapshot_evidence':{'request_completed_at_utc':NOW.isoformat()}},
        (NOW+timedelta(seconds=12.5)).isoformat())==12.5
    assert scanner._quote_assessment_delay({'snapshot_evidence':{'request_completed_at_utc':'unknown'}},NOW.isoformat()) is None


def test_timestamp_origin_survives_trace_saturation_in_existing_snapshot_attempts(native,monkeypatch,clock,thresholds,capsys):
    native._quote_trace.MAX_LOGS=1
    install_ticks(native,monkeypatch,NOW+timedelta(seconds=.842))
    result=client_for(native).snapshot_stock(contract())
    assert native._quote_trace.suppressed_logs>0
    origin=result.snapshot_attempts[0]
    assert origin['timestamp_input']['raw_input']==str((NOW+timedelta(seconds=.842)).timestamp())
    assert origin['timestamp_assessment']['reason']=='MD_TIMESTAMP_FUTURE'
    row=context()
    row.update(quote_timestamp_utc=result.timestamp_utc,quote_request_id=result.request_id,
        data_quality_flags=list(result.data_quality_flags),snapshot_evidence={'snapshot_attempts':result.snapshot_attempts,
        'request_completed_at_utc':result.request_completed_at_utc})
    capsys.readouterr()
    assert scanner._refresh_provisional_shortlist([row],NS(refresh_quote=lambda _:pytest.fail('future requested refresh')),
        'RTH_MID',{},1,thresholds,{})==[]
    log=capsys.readouterr().out
    assert "timestamp_origin={'timestamp_input': {'raw_input':" in log
    assert 'MarketDataClient._snapshot_stock_uncached' in log
    assert 'acquisition_to_assessment_seconds=0.0' in log


def test_scanner_first_assessor_uses_actual_classification_clock(monkeypatch):
    moments=iter([NOW,NOW+timedelta(microseconds=10)])
    calls=[]
    def now(*args):
        current=next(moments);calls.append(current);return current
    monkeypatch.setattr(scanner,'datetime',NS(now=now))
    row=context();row.update(quote_timestamp_utc=(NOW+timedelta(microseconds=1)).isoformat(),data_quality_flags=[])
    assert scanner._stale_market_data_drop(row)=='DROP_FUTURE_MARKET_DATA'
    assert row['quote_time_assessments']['MD_TIMESTAMP_FUTURE']['assessed_at_utc']==NOW.isoformat()
    assert len(calls)==1


def test_cache_first_future_origin_survives_saturated_trace(native,monkeypatch,clock,thresholds,capsys):
    from src.core.acquisition import acquisition_scope
    native._quote_trace.MAX_LOGS=1
    install_ticks(native,monkeypatch,NOW)
    client=client_for(native);client.ib=native
    with acquisition_scope(lambda:False):
        fresh=client.snapshot_stock(contract())
        assert 'MD_TIMESTAMP_FUTURE' not in fresh.data_quality_flags
        clock.value=NOW-timedelta(microseconds=1)
        cached=client.snapshot_stock(contract())
    assert cached is fresh and 'MD_TIMESTAMP_FUTURE' in cached.data_quality_flags
    attempt=cached.snapshot_attempts[0]
    assert attempt['timestamp_assessment']['reason'] is None
    first=attempt['first_time_rejection']
    assert first['assessor']=='MarketDataClient.snapshot_stock.cache'
    assert first['assessed_at_utc']==clock.value.isoformat()
    assert first['timestamp_input']['decoded_utc']==NOW.isoformat()
    assert first['request_id']==cached.request_id and first['client_id']==cached.client_id
    clock.value=NOW+timedelta(seconds=1)
    row=context();row.update(quote_timestamp_utc=cached.timestamp_utc,quote_request_id=cached.request_id,
        data_quality_flags=list(cached.data_quality_flags),snapshot_evidence={'snapshot_attempts':cached.snapshot_attempts})
    capsys.readouterr()
    assert scanner._refresh_provisional_shortlist([row],NS(refresh_quote=lambda _:pytest.fail('historical future retried')),
        'RTH_MID',{},1,thresholds,{})==[]
    assert 'MarketDataClient.snapshot_stock.cache' in capsys.readouterr().out
    assert attempt['first_time_rejection']==first and not native._active_market_req_ids


def test_failed_future_refresh_retains_origin_after_native_trace_saturation(native,monkeypatch,clock,thresholds,capsys):
    native._quote_trace.MAX_LOGS=1
    install_ticks(native,monkeypatch,NOW+timedelta(seconds=.342))
    snapshot=client_for(native).snapshot_stock(contract())
    row=context();row.update(symbol=snapshot.symbol,quote_timestamp_utc=(NOW-timedelta(seconds=90)).isoformat())
    quote=NS(symbol=snapshot.symbol,timestamp_utc=snapshot.timestamp_utc,timestamp_source=snapshot.timestamp_source,
        request_id=snapshot.request_id,data_quality_flags=snapshot.data_quality_flags,
        snapshot_evidence={'snapshot_attempts':snapshot.snapshot_attempts})
    capsys.readouterr()
    scanner._refresh_shortlisted_quote(row,NS(refresh_quote=lambda _:quote),'RTH_MID',{})
    log=capsys.readouterr().out
    assert 'status=failed error=ValueError stage=REFRESH_UNAVAILABLE_FLAGS' in log
    assert "timestamp_origin={'timestamp_input': {'raw_input':" in log
    assert 'MarketDataClient._snapshot_stock_uncached' in log
    assert row['quote_timestamp_utc']==(NOW-timedelta(seconds=90)).isoformat()
    assert scanner._stale_market_data_drop(row)=='DROP_STALE_MARKET_DATA'


@pytest.mark.parametrize("symbol", [["AEMD"], {"symbol": "AEMD"}, 7, True, " ", None])
@pytest.mark.parametrize("stage", ["cached_focus", "setup_handoff", "strategy_use"])
def test_ross_quote_filter_preserves_valid_row_after_malformed_symbol(symbol, stage):
    evidence = freshness.quote_evidence(NOW, "LAST_TRADE")
    malformed = {"symbol": symbol, "quote_evidence": evidence}
    valid = NS(symbol="AEMD", quote_evidence=evidence)
    rejections = {}
    assert freshness.filter_quote_rows(
        [malformed, valid], stage=stage, snapshots={"AEMD": None}, rejection_reasons=rejections,
    ) == [valid]
    assert not rejections


@pytest.mark.parametrize("symbol", [["AEMD"], 7, "   "])
def test_direct_ross_admission_preserves_a_valid_row_after_malformed_symbol(symbol, monkeypatch, tmp_path):
    from src.strategies import ross_momentum_strategy_v1 as runtime
    from test_pr1082_trigger_to_intent_terminal_semantics import _base_strategy, _watchlist_row

    evidence = freshness.quote_evidence(NOW, "LAST_TRADE")
    valid = dict(_watchlist_row(), symbol="AEMD", con_id=123, quote_evidence=evidence)
    malformed = dict(valid, symbol=symbol)
    foreign = MarketSnapshot(
        symbol="AEMD", con_id=456, last=5.0, bid=4.99, ask=5.01, asof_utc=NOW,
        market_timestamp_utc=NOW, timestamp_source="LAST_TRADE",
    )
    strategy = _base_strategy(monkeypatch, tmp_path, state="ready")
    monkeypatch.setattr(runtime, "build_runtime_pattern_inputs",
                        lambda **_: pytest.fail("Invalid symbol or foreign quote reached setup"))

    assert strategy.process_watchlist(watchlist=[malformed, valid], snapshots={"AEMD": foreign},
                                     session_label="RTH_OPEN", timestamp_utc=NOW.isoformat(),
                                     mode=RunMode.READ_ONLY, session_phase="RTH_OPEN") == []
    assert strategy.last_evaluated_symbols == ["AEMD"]
    assert strategy.last_symbol_terminal_outcomes["AEMD"]["reason"] == "FOREIGN_QUOTE_SECURITY"


@pytest.mark.parametrize("changes", [
    {"symbol": "FOREIGN"}, {"con_id": 456}, {"con_id": True},
    {"asof_utc": NOW + timedelta(microseconds=1)},
    {"field_received_at_utc": {"ask": NOW + timedelta(microseconds=1)}},
])
def test_manual_fallback_rejects_foreign_or_causally_invalid_snapshot(changes):
    manual = NS(symbol="AEMD", con_id=123, watchlist_source="MANUAL_FOCUS", quote_evidence=None)
    snapshot = MarketSnapshot(
        symbol="AEMD", con_id=123, last=5.0, bid=4.99, ask=5.01, asof_utc=NOW,
        market_timestamp_utc=NOW, timestamp_source="LAST_TRADE",
    )
    assert freshness.filter_quote_rows(
        [manual], snapshots={"AEMD": replace(snapshot, **changes)}, stage="setup_handoff",
    ) == []
    valid, = freshness.filter_quote_rows([manual], snapshots={"AEMD": snapshot}, stage="setup_handoff")
    assert valid.quote_evidence["timestamp_utc"] == NOW.isoformat()
    assert manual.quote_evidence is None


@dataclass(frozen=True)
class IncompleteManualRow:
    symbol: str
    watchlist_source: str


@pytest.mark.parametrize("row_type", [
    IncompleteManualRow,
    namedtuple("ManualTuple", ["symbol", "watchlist_source"]),
])
def test_ross_runner_keeps_next_manual_row_when_quote_cannot_be_attached(row_type, monkeypatch, capsys):
    from src.strategies import ross_momentum_strategy_v1 as runtime
    from src.strategy.strategy_runner import StrategyRunner

    invalid = row_type("INVALID", "MANUAL_FOCUS")
    control = NS(symbol="CONTROL", watchlist_source="MANUAL_FOCUS", quote_evidence=None)
    snapshots = {
        row.symbol: MarketSnapshot(
            symbol=row.symbol, bid=4.99, ask=5.01, last=5.0,
            asof_utc=NOW, market_timestamp_utc=NOW, timestamp_source="LAST_TRADE",
        )
        for row in (invalid, control)
    }
    evaluated = []

    def no_setup(*, symbol, **_):
        evaluated.append(symbol)
        return None, ()

    monkeypatch.setattr(runtime, "build_runtime_pattern_inputs", no_setup)
    set_config_overrides({
        "SELECTED_STRATEGY": "ross_momentum", "ROSS_MOMENTUM_STRATEGY_ENABLED": True,
        "ROSS_VALIDATION_OVERRIDE_ENABLED": False, "LIVE_EXECUTION_PROBE_MODE": False,
        "RUN_MODE": "READ_ONLY",
    })
    try:
        runner = StrategyRunner()
        assert runner.process(
            strategy_key="ross_momentum", watchlist=[invalid, control], snapshots=snapshots,
            session_label="RTH_OPEN", timestamp_utc=NOW.isoformat(),
            mode=RunMode.READ_ONLY, session_phase="RTH_OPEN",
        ) == []
    finally:
        set_config_overrides(None)
    assert evaluated == ["CONTROL"]
    assert control.quote_evidence is None
    assert "symbol=INVALID reason=INVALID_QUOTE_ROW" in capsys.readouterr().out
