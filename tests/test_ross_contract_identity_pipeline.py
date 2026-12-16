from __future__ import annotations

from types import SimpleNamespace

import pytest
from ibapi.client import EClient
from ibapi.contract import Contract, ContractDetails

from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
from src.market_data.market_snapshot_enricher import MarketSnapshotEnricher
from src.market_data.candidate_identity import CandidateIdentity, bridge_identity_keys
from src.scanner import scanner_runner
from src.scanner.scanner_runner import (
    GateThresholds,
    _build_symbol_context,
    _enrichment_audit_summary,
    _evaluate_focus_gates,
    _gate_outcome_summary,
    _populate_pct_change,
    _scanner_contract_view,
)


class DummyConnectionManager:
    def __init__(self, client):
        self._client = client

    def get_client(self):
        return self._client


class DummyProvider:
    def __init__(self) -> None:
        self.source_name = "MOCK"
        self.last_scan_details = {
            "symbol_details": {
                "BRK B": {
                    "conId": 101,
                    "secType": "STK",
                    "exchange": "SMART",
                    "primaryExchange": "NYSE",
                    "tradingClass": "BRK B",
                    "localSymbol": "BRK B",
                    "currency": "USD",
                },
                "ABC PRA": {
                    "conId": 202,
                    "secType": "STK",
                    "exchange": "SMART",
                    "primaryExchange": "NASDAQ",
                    "tradingClass": "ABC PRA",
                    "localSymbol": "ABC PRA",
                    "currency": "USD",
                },
            }
        }

    def get_quote(self, symbol: str):
        from quote_fixtures import current_broker_time
        return SimpleNamespace(timestamp_utc=current_broker_time().isoformat(), timestamp_source='LAST_TRADE',
            bid=10.9,
            ask=11.1,
            last=11.0,
            close=None,
            open=10.5,
            high=11.5,
            low=10.25,
            vwap=10.8,
            volume=250_000,
            change_percent=None,
            persisted_pct_change=None,
            persisted_rvol=None,
            data_quality_flags=[],
        )

    def get_intraday_stats(self, symbol: str):
        return SimpleNamespace(
            current_intraday_volume=250_000,
            average_daily_volume_20d=1_000_000,
            average_daily_volume_window_days=20,
            relative_volume=2.5,
            day_high=11.5,
        )

    def get_prev_close(self, symbol: str):
        mapping = {"BRK B": 10.0, "ABC PRA": 8.0}
        return mapping.get(symbol)

    def get_previous_rth_close(self, identity):
        return self.get_prev_close(getattr(identity, "symbol", identity))

    def get_average_daily_volume(self, identity, window: int):
        stats = self.get_intraday_stats(getattr(identity, "symbol", identity))
        return stats.average_daily_volume_20d, min(window, stats.average_daily_volume_window_days)

    def get_daily_bars(self, identity, lookback_days: int):
        symbol = getattr(identity, "symbol", identity)
        prev = self.get_prev_close(symbol)
        avg, window = self.get_average_daily_volume(identity, lookback_days)
        return [SimpleNamespace(date=f"2026-01-{idx+1:02d}", close=prev, volume=avg) for idx in range(window)]


def _build_client() -> IbkrClient:
    return IbkrClient(
        host="127.0.0.1",
        port=4001,
        client_id=1,
        snapshot_timeout_seconds=1,
        market_data_type="DELAYED",
        readonly_enabled=True,
    )


def test_scanner_candidate_snapshot_merge_preserves_contract_identity(monkeypatch):
    client = _build_client()

    def fake_resolve(symbol: str, exchange: str = "SMART", currency: str = "USD"):
        resolved = Contract()
        resolved.symbol = "BRK"
        resolved.localSymbol = symbol
        resolved.tradingClass = symbol
        resolved.secType = "STK"
        resolved.exchange = exchange
        resolved.currency = currency
        resolved.conId = 101
        details = ContractDetails()
        details.contract = resolved
        return details

    def fake_req_mkt_data(self, req_id, contract, generic_tick_list, snapshot, regulatory_snapshot, options):
        self.tickPrice(req_id, 4, 11.0, None)
        self.tickPrice(req_id, 1, 10.9, None)
        self.tickPrice(req_id, 2, 11.1, None)
        self.tickSize(req_id, 8, 250000)

    monkeypatch.setattr(client, "resolve_contract", fake_resolve)
    monkeypatch.setattr(EClient, "reqMktData", fake_req_mkt_data)
    monkeypatch.setattr(EClient, "cancelMktData", lambda self, req_id: None)

    enricher = MarketSnapshotEnricher(connection_manager=DummyConnectionManager(client), batch_timeout_seconds=0.2)
    snapshots = enricher.fetch_snapshots(
        ["BRK B"],
        contract_details_by_symbol={
            "BRK B": {
                "symbol": "BRK B",
                "secType": "STK",
                "conId": 101,
                "exchange": "SMART",
                "primaryExchange": "NYSE",
                "tradingClass": "BRK B",
                "localSymbol": "BRK B",
                "currency": "USD",
            }
        },
    )

    assert snapshots["BRK B"]["last_price"] == 11.0
    assert enricher.last_fetch_diagnostics["BRK B"]["identity_key"] == "conid:101"


def test_reference_close_hydration_merges_into_same_candidate_and_pct_change_becomes_non_null():
    provider = DummyProvider()
    context = {
        "symbol": "BRK B",
        "session": "PRE",
        "last_price": 11.0,
        "prev_close": None,
        "rth_open_price": 10.5,
        "rth_close_price": None,
        "ibkr_change_pct": None,
        "persisted_pct_change": None,
        "con_id": 101,
        "exchange": "SMART",
        "primary_exchange": "NYSE",
        "trading_class": "BRK B",
        "local_symbol": "BRK B",
        "currency": "USD",
        "instrument_type": "STK",
        "data_quality_flags": [],
    }

    _populate_pct_change(context, provider)

    assert context["reference_price"] == 10.0
    assert context["pct_change"] == 10.0
    assert context["gap_pct_resolved"] == round(((11.0 - 10.5) / 10.5) * 100.0, 2)


def test_rvol_baseline_hydration_merges_into_same_candidate_and_focus_gate_reads_it():
    provider = DummyProvider()
    context = _build_symbol_context(provider=provider, symbol="BRK B", session_label="PRE", float_cache={}, include_pct_change=True)
    assert context is not None
    context.update(
        {
            "catalyst_present": True,
            "news_present": True,
            "spread_pct": 0.01,
            "float_shares": 5_000_000,
        }
    )
    thresholds = GateThresholds(
        min_price=1.0,
        max_price=20.0,
        min_pct_change=5.0,
        max_pct_change=None,
        watchlist_rvol_min=0.5,
        focus_rvol_min=0.5,
        focus_volume_min=1000,
        focus_volume_min_early_rth=1000,
        focus_volume_min_early_rth_ratio=0.1,
        min_volume=1000,
        min_premarket_volume=1000,
        max_float=50_000_000,
        spread_max_pct=0.05,
        min_dollar_volume=None,
        require_price=True,
        require_bid_ask=False,
        require_catalyst=False,
        allow_halts=True,
        allow_ssr=True,
        allow_unknown_float=True,
    )

    assert context["avg_volume_20d"] == 1_000_000
    assert context["rvol_discovery"] is not None
    assert _evaluate_focus_gates(context, thresholds) is None


def test_symbols_with_unusual_forms_do_not_break_identity_alias_mapping():
    identity = CandidateIdentity.from_mapping(
        {
            "symbol": "ABC PRA",
            "conId": 202,
            "secType": "STK",
            "exchange": "SMART",
            "primaryExchange": "NASDAQ",
            "tradingClass": "ABC PRA",
            "localSymbol": "ABC PRA",
            "currency": "USD",
        }
    )

    assert identity.key == "conid:202"
    assert bridge_identity_keys(identity) == ("conid:202",)


def test_pre_session_candidate_with_valid_prior_close_and_snapshot_price_produces_pct_change_and_gap():
    provider = DummyProvider()
    context = _build_symbol_context(provider=provider, symbol="BRK B", session_label="PRE", float_cache={}, include_pct_change=True)

    assert context is not None
    assert context["reference_label"] == "LAST_RTH_CLOSE"
    assert context["pct_change_resolved"] == 10.0
    assert context["gap_pct_resolved"] == round(((11.0 - 10.5) / 10.5) * 100.0, 2)


def test_summary_audit_fields_distinguish_true_gate_passes_from_prep_backfill_and_seeding():
    contexts = [
        {"symbol": "LIVE", "promotion_reason": "LIVE_SCAN", "prep_seeded": False, "reference_price": 10.0, "pct_change": 5.0, "gap_pct_resolved": 5.0, "rvol_discovery": 2.0, "float_shares": 1_000_000, "last_price": 10.5},
        {"symbol": "BACK", "promotion_reason": "PREP_CONTEXT_BACKFILL", "prep_seeded": False},
        {"symbol": "SEED", "promotion_reason": "PREP_WATCHLIST_SEEDED", "prep_seeded": True},
    ]

    enrich = _enrichment_audit_summary(contexts)
    summary = _gate_outcome_summary(contexts)

    assert enrich["reference_ok"] == 1
    assert enrich["pct_ready"] == 1
    assert summary["true_gate_pass_count"] == 1
    assert summary["backfill_count"] == 1
    assert summary["seeded_count"] == 1
    assert summary["degraded_fallback_survivor_count"] == 0
    assert summary["all_backfilled"] is False


def test_all_backfill_watchlist_is_flagged_non_operational() -> None:
    contexts = [
        {"symbol": "BACK1", "promotion_reason": "PREP_CONTEXT_BACKFILL", "prep_seeded": False},
        {"symbol": "BACK2", "promotion_reason": "PREP_CONTEXT_BACKFILL", "prep_seeded": False},
    ]

    summary = _gate_outcome_summary(contexts)

    assert summary["true_gate_pass_count"] == 0
    assert summary["backfill_count"] == 2
    assert summary["all_backfilled"] is True


def test_non_operational_backfill_marker_is_applied_when_qualification_dead() -> None:
    contexts = [
        {"symbol": "BACK1", "promotion_reason": "PREP_CONTEXT_BACKFILL", "prep_seeded": False, "data_quality_flags": []},
        {"symbol": "LIVE", "promotion_reason": "LIVE_SCAN", "prep_seeded": False, "data_quality_flags": []},
    ]

    scanner_runner._apply_non_operational_backfill_markers(contexts, qualification_dead=True)

    assert contexts[0]["qualification_dead"] is True
    assert contexts[0]["scanner_operational"] is False
    assert "NON_OPERATIONAL_BACKFILL" in contexts[0]["data_quality_flags"]
    assert contexts[1].get("qualification_dead") is None


def test_reference_resolver_reads_persistent_cache_on_subsequent_attempts(tmp_path):
    from src.market_data.reference_resolver import CanonicalReferenceResolver, PersistentReferenceCache

    provider = DummyProvider()
    cache = PersistentReferenceCache(tmp_path / 'reference_cache.json')
    resolver = CanonicalReferenceResolver(cache)
    identity = CandidateIdentity.from_mapping(provider.last_scan_details['symbol_details']['BRK B'] | {'symbol': 'BRK B'})

    first = resolver.resolve(
        identity=identity,
        provider=provider,
        session_label='PRE',
        current_volume=250_000,
        intraday_avg_volume_20d=None,
        current_last_price=11.0,
        rth_open_price=10.5,
        rth_close_price=None,
        ibkr_change_pct=None,
        persisted_pct_change=None,
    )
    assert first.reference_price == 10.0

    class BrokenProvider(DummyProvider):
        def get_daily_bars(self, identity, lookback_days: int):
            return []

        def get_prev_close(self, symbol: str):
            return None

        def get_previous_rth_close(self, identity):
            return None

    second = CanonicalReferenceResolver(cache).resolve(
        identity=identity,
        provider=BrokenProvider(),
        session_label='PRE',
        current_volume=250_000,
        intraday_avg_volume_20d=None,
        current_last_price=11.0,
        rth_open_price=10.5,
        rth_close_price=None,
        ibkr_change_pct=None,
        persisted_pct_change=None,
    )
    assert second.reference_price == 10.0
    assert second.reference_source == 'PERSISTENT_CACHE_PREV_CLOSE'


def test_reference_resolver_exposes_explicit_failure_reasons_when_history_unavailable(tmp_path):
    from src.market_data.reference_resolver import CanonicalReferenceResolver, PersistentReferenceCache

    class EmptyProvider(DummyProvider):
        def get_intraday_stats(self, symbol: str):
            return SimpleNamespace(
                current_intraday_volume=250_000,
                average_daily_volume_20d=None,
                average_daily_volume_window_days=None,
                relative_volume=None,
                day_high=None,
            )

        def get_daily_bars(self, identity, lookback_days: int):
            return []

    resolver = CanonicalReferenceResolver(PersistentReferenceCache(tmp_path / 'reference_cache.json'))
    identity = CandidateIdentity.from_mapping({'symbol': 'MISS', 'conId': 999, 'exchange': 'SMART', 'currency': 'USD'})
    result = resolver.resolve(
        identity=identity,
        provider=EmptyProvider(),
        session_label='PRE',
        current_volume=250_000,
        intraday_avg_volume_20d=None,
        current_last_price=11.0,
        rth_open_price=10.5,
        rth_close_price=None,
        ibkr_change_pct=None,
        persisted_pct_change=None,
    )
    assert result.reference_failure_reason == 'HISTORY_UNAVAILABLE'
    assert result.rvol_failure_reason == 'ADV20_UNAVAILABLE'


def test_reference_resolver_rejects_symbol_alias_cycle_cache_hits_for_conid_identities():
    from src.market_data.reference_resolver import CanonicalReferenceResolver

    resolver = CanonicalReferenceResolver()
    identity = CandidateIdentity.from_mapping({"symbol": "ZENA", "conId": 722705694, "exchange": "SMART", "currency": "USD"})
    other = CandidateIdentity.from_mapping({"symbol": "SCM", "conId": 750199774, "exchange": "SMART", "currency": "USD"})
    resolver._cycle_cache["symbol:SCM"] = SimpleNamespace(identity_key=other.key)

    with pytest.raises(AssertionError, match="non-conId cycle cache key"):
        resolver._verify_cache_hit(identity=identity, lookup_key="symbol:SCM", result_identity_key=other.key, source="cycle")


def test_reference_resolver_rejects_cross_conid_cycle_cache_reuse():
    from src.market_data.reference_resolver import CanonicalReferenceResolver

    resolver = CanonicalReferenceResolver()
    identity = CandidateIdentity.from_mapping({"symbol": "PDYN", "conId": 111, "exchange": "SMART", "currency": "USD"})

    with pytest.raises(AssertionError, match="reused another instrument's cycle cache entry"):
        resolver._verify_cache_hit(identity=identity, lookup_key="conid:111", result_identity_key="conid:421139451", source="cycle")


def test_persistent_cache_writes_only_conid_keys_for_conid_backed_identities(tmp_path):
    from src.market_data.reference_resolver import CanonicalReferenceResolver, PersistentReferenceCache

    provider = DummyProvider()
    cache = PersistentReferenceCache(tmp_path / 'reference_cache.json')
    identity = CandidateIdentity.from_mapping(provider.last_scan_details['symbol_details']['BRK B'] | {'symbol': 'BRK B'})

    CanonicalReferenceResolver(cache).resolve(
        identity=identity,
        provider=provider,
        session_label='PRE',
        current_volume=250_000,
        intraday_avg_volume_20d=None,
        current_last_price=11.0,
        rth_open_price=10.5,
        rth_close_price=None,
        ibkr_change_pct=None,
        persisted_pct_change=None,
    )

    payload = cache.path.read_text(encoding='utf-8')
    assert 'conid:101' in payload
    assert 'symbol:BRK B' not in payload


def test_live_pre_context_with_broker_rows_does_not_end_with_zero_reference_summary():
    provider = DummyProvider()
    contexts = [
        _build_symbol_context(provider=provider, symbol='BRK B', session_label='PRE', float_cache={}, include_pct_change=True),
        _build_symbol_context(provider=provider, symbol='ABC PRA', session_label='PRE', float_cache={}, include_pct_change=True),
    ]
    contexts = [context for context in contexts if context]

    enrich = _enrichment_audit_summary(contexts)

    assert enrich['candidates'] == 2
    assert enrich['reference_ok'] > 0
    assert enrich['pct_ready'] > 0
    assert enrich['rvol_ready'] > 0


def test_pr1075_scanner_contract_counts_live_watchlist_separately_from_prep_context() -> None:
    contexts = [
        {"symbol": "JUNS", "promotion_reason": "LIVE_SCAN", "watchlist_source": "LIVE_SCAN", "prep_seeded": False},
        {"symbol": "SUGP", "promotion_reason": "LIVE_SCAN", "watchlist_source": "LIVE_SCAN", "prep_seeded": False},
        {"symbol": "QQQ", "promotion_reason": "PREP_WATCHLIST_SEEDED", "watchlist_source": "PREP_SEEDED", "prep_seeded": True, "live_confirmation_pending": True},
        {"symbol": "SPY", "data_quality_flags": ["PREP_WATCHLIST_SEEDED"]},
    ]

    contract = _scanner_contract_view(
        top_n_symbols=["JUNS", "SUGP"],
        watchlist_contexts=contexts,
        focus_symbols=[],
        requested_top_n=2,
    )

    assert contract["contract_valid"] is True
    assert contract["contract_scope"] == "LIVE_SCANNER_SELECTION"
    assert contract["top_n"] == 2
    assert contract["watchlist_k"] == 2
    assert contract["focus_m"] == 0
    assert contract["live_scanner_watchlist_k_symbols"] == ["JUNS", "SUGP"]
    assert contract["prep_context_watchlist_symbols"] == ["QQQ", "SPY"]
    assert contract["restored_watchlist_symbols"] == ["JUNS", "SUGP", "QQQ", "SPY"]
    assert contract["restored_watchlist_count"] == 4


def test_pr1075_scanner_contract_rejects_genuine_live_watchlist_overflow() -> None:
    contexts = [
        {"symbol": "JUNS", "promotion_reason": "LIVE_SCAN", "watchlist_source": "LIVE_SCAN"},
        {"symbol": "SUGP", "promotion_reason": "LIVE_SCAN", "watchlist_source": "LIVE_SCAN"},
        {"symbol": "LIVE3", "promotion_reason": "LIVE_SCAN", "watchlist_source": "LIVE_SCAN"},
    ]

    contract = _scanner_contract_view(
        top_n_symbols=["JUNS", "SUGP"],
        watchlist_contexts=contexts,
        focus_symbols=[],
        requested_top_n=2,
    )

    assert contract["contract_valid"] is False
    assert contract["top_n"] == 2
    assert contract["watchlist_k"] == 3
    assert contract["prep_context_watchlist_symbols"] == []


def test_premarket_volume_trace_distinguishes_decision_and_clock(monkeypatch):
    from src.market_data import session_pct_change
    from src.scanner import scanner_runner
    monkeypatch.setattr(session_pct_change, "_session_elapsed_and_full_seconds", lambda phase: (1, 2))
    context = _build_symbol_context(provider=DummyProvider(), symbol="BRK B", session_label="PRE",
                                    float_cache={}, include_pct_change=True)
    trace = scanner_runner._rvol_baseline_trace("BRK B", context)
    assert "source=PHASE_MODEL " in trace
    assert "expected_phase_volume=50000.0 " in trace
    assert "expected_source=PHASE_RATIO:PRE " in trace
    assert "scanner_rvol=5.0 " in trace
    assert "telemetry_method=SESSION_NORMALIZED_RVOL " in trace
    assert "telemetry_rvol=0.5 " in trace


def test_volume_logging_does_not_take_over_history_attempt(monkeypatch):
    from contextlib import contextmanager
    from src.core import acquisition
    from src.scanner import scanner_runner

    attempts = []

    @contextmanager
    def track():
        attempts.append("begin")
        with original():
            yield
        attempts.append("end")

    original = acquisition.historical_enrichment_attempt
    monkeypatch.setattr(acquisition, "historical_enrichment_attempt", track)
    scanner_runner._rvol_baseline_trace("BRK B", {})
    assert attempts == []
    class InstrumentedProvider(DummyProvider):
        def get_quote(self, symbol):
            attempts.append("quote")
            return super().get_quote(symbol)

    scanner_runner._build_symbol_context(provider=InstrumentedProvider(), symbol="BRK B", session_label="PRE",
                                         float_cache={}, include_pct_change=True)
    # Nested history helpers may also use the guard. The outer one must
    # already be active before the first quote and close after all helpers.
    assert attempts[:2] == ["begin", "quote"]
    assert attempts[-1] == "end"
    assert attempts.count("begin") == attempts.count("end")


@pytest.mark.parametrize("raw", [2**127 - 1, float(2**127 - 1), True, "100000", -1, 150000])
def test_read_only_raw_volume_excludes_missing_sizes(monkeypatch, raw):
    monkeypatch.setattr(scanner_runner, "get_run_mode", lambda: scanner_runner.RunMode.READ_ONLY)
    provider = DummyProvider()
    quote = provider.get_quote("BRK B")
    quote.volume_evidence = {"raw_value": raw, "unit": "UNKNOWN"}
    result = _build_symbol_context(provider, "BRK B", "PRE", quote_override=quote, float_cache={})
    assert "VOLUME_UNIT_UNVERIFIED" in result["data_quality_flags"]
    if raw == 150000:
        assert result["volume"] == raw
        assert scanner_runner.READ_ONLY_VOLUME_DIAGNOSTIC in result["data_quality_flags"]
    else:
        assert result["volume"] is None
        assert scanner_runner.READ_ONLY_VOLUME_DIAGNOSTIC not in result["data_quality_flags"]
        assert "MISSING_VOLUME" in result["data_quality_flags"]
