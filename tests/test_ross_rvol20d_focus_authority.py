from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

from src.core.orchestrator import CoreOrchestrator
from src.domain.volume_evidence import ross_adv20_volume_rejection
from src.ibkr.market_data_client import (
    HistoricalDataResult,
    MarketDataClient,
    average_daily_bar_volume,
    selected_prior_daily_dates,
)
from src.market_data.candidate_identity import CandidateIdentity
from src.market_data.reference_resolver import CanonicalReferenceResolver, HistoricalDailyBar
from src.scanner import scanner_runner
from src.scanner.providers.ibkr_provider import IbkrScannerProvider
from src.scanner.scanner_runner import (
    GateThresholds,
    _evaluate_focus_gates,
    _evaluate_watchlist_gates,
    _forced_premarket_focus_eligible,
    _strict_ross_rvol_20d,
)
from src.strategies.ross_momentum.strategy_policy import (
    RossMomentumPolicy,
    stock_selection_policy_for_session_phase,
)


def _thresholds(*, strict: bool = True) -> GateThresholds:
    return GateThresholds(
        min_price=1.0,
        max_price=20.0,
        min_pct_change=5.0,
        max_pct_change=None,
        watchlist_rvol_min=2.0,
        focus_rvol_min=5.0,
        focus_volume_min=100,
        focus_volume_min_early_rth=100,
        focus_volume_min_early_rth_ratio=0.25,
        min_volume=100,
        min_premarket_volume=100,
        max_float=20_000_000,
        spread_max_pct=None,
        min_dollar_volume=None,
        require_price=True,
        require_bid_ask=False,
        require_catalyst=False,
        allow_halts=False,
        allow_ssr=True,
        allow_unknown_float=False,
        session_focus_volume_min={"RTH_OPEN": 100, "PRE": 100},
        focus_pct_change_min=10.0,
        live_quality_pct_change_min=10.0,
        live_quality_required=True,
        ross_daily_volume=strict,
    )


def test_orchestrator_reports_strict_rvol_for_ross_only():
    candidate = NS(rvol_20d=6.25, rvol=1.1)

    assert CoreOrchestrator._candidate_rvol_for_strategy(
        candidate,
        "ross_momentum",
    ) == 6.25
    assert CoreOrchestrator._candidate_rvol_for_strategy(
        candidate,
        "statistical_intraday_momentum",
    ) == 1.1
    rejected = NS(
        rvol_20d=None,
        rvol_20d_reason="ROSS_RVOL_ADV20_BASIS_MISMATCH",
        rvol=9.0,
    )
    assert CoreOrchestrator._candidate_rvol_for_strategy(
        rejected,
        "ross_momentum",
    ) is None


def _evidence(*, shares: int = 500) -> dict[str, object]:
    now = datetime.now(timezone.utc)
    return {
        "raw_value": shares,
        "shares": shares,
        "source": "IBKR_NATIVE_TICK_SIZE",
        "tick_type": 8,
        "session_basis": "IBKR_CURRENT_TRADING_DAY_CUMULATIVE",
        "symbol": "ROSSX",
        "con_id": 123,
        "security_type": "STK",
        "exchange": "SMART",
        "currency": "USD",
        "primary_exchange": "NASDAQ",
        "trading_class": "NMS",
        "local_symbol": "ROSSX",
        "request_id": 17,
        "client_id": 71,
        "connection_epoch": 3,
        "server_version": 226,
        "sdk_distribution": "9.81.1.post1",
        "received_at_utc": now.isoformat(),
        "market_timestamp_utc": now.isoformat(),
        "market_data_status": "LIVE",
        "mixed_volume_tick_types": False,
        "nonlive_type_observed": False,
        "broker_error_observed": False,
        "unit": "SHARES",
        "unit_source": "TWS_WATCHLIST_SHARE_COMPARISON",
        "calibration_id": "cal-rossx",
    }


def _basis(*, average: int = 100, count: int = 20) -> dict[str, object]:
    completed = datetime.now(timezone.utc)
    start = completed.date() - timedelta(days=28)
    dates = tuple((start + timedelta(days=index)).isoformat() for index in range(count))
    return {
        "basis": "IBKR_RTH_TRADES_DAILY",
        "contract_identity": {
            "symbol": "ROSSX",
            "con_id": 123,
            "sec_type": "STK",
            "exchange": "SMART",
            "primary_exchange": "NASDAQ",
            "trading_class": "NMS",
            "currency": "USD",
            "local_symbol": "ROSSX",
        },
        "con_id": 123,
        "client_id": 71,
        "connection_epoch": 3,
        "server_version": 226,
        "sdk_distribution": "9.81.1.post1",
        "request_id": 91,
        "request_duration": "35 D",
        "request_end": "",
        "request_bar_size": "1 day",
        "request_what_to_show": "TRADES",
        "request_use_rth": 1,
        "request_format_date": 1,
        "request_keep_up_to_date": False,
        "request_chart_options_empty": True,
        "completed_at_utc": completed.isoformat(),
        "end_received": True,
        "unit": "SHARES",
        "calibration_id": "cal-rossx",
        "average": average,
        "total_shares": average * count,
        "sample_count": count,
        "selected_dates": dates,
    }


def _context(*, daily: float = 5.0, phase: float = 6.23, session: str = "RTH_OPEN") -> dict[str, object]:
    shares = int(round(daily * 100))
    basis = _basis(average=100)
    context = {
        "symbol": "ROSSX",
        "con_id": 123,
        "session": session,
        "pct_change": 18.0,
        "scanner_rvol": phase,
        "rvol_phase": phase,
        "rvol_discovery": 10.71,
        "volume": shares,
        "premarket_volume": shares,
        "dollar_volume": 3_500.0,
        "last_price": 7.0,
        "float_shares": 8_000_000,
        "spread_pct": 0.01,
        "bid": 6.99,
        "ask": 7.01,
        "catalyst_present": True,
        "halted": False,
        "ssr": False,
        "quote_request_id": 17,
        "volume_evidence": _evidence(shares=shares),
        "adv20_volume_basis": basis,
        "avg_volume_20d": basis["average"],
        "average_daily_volume_window_days": basis["sample_count"],
    }
    context["rvol_20d"], context["rvol_20d_reason"] = _strict_ross_rvol_20d(context)
    return context


def test_ross_window_20_requests_exact_35_days_without_changing_observed_count() -> None:
    calls: list[dict[str, object]] = []

    class Owner:
        def daily_bars_from_history(self, contract, **kwargs):
            calls.append(kwargs)
            return HistoricalDataResult(
                "COMPLETE_BARS", (NS(date="2026-01-02", volume=100),), True
            )

    result = MarketDataClient.average_daily_volume_from_history(
        Owner(), "ROSSX", window=20, lookback_days=35,
    )

    assert calls == [{"lookback_days": 35, "use_rth": True}]
    assert (result.average, result.window) == (100, 1)


def test_generic_window_20_preserves_twenty_day_acquisition() -> None:
    calls: list[dict[str, object]] = []

    class Owner:
        daily_bars_from_history = MarketDataClient.daily_bars_from_history
        _daily_history_uncached = MarketDataClient._daily_history_uncached

        def _canonicalize_history_contract(self, contract):
            return NS(symbol=contract)

        def _request_daily_history_with_fallback(self, contract, **kwargs):
            return self._daily_history_uncached(contract, **kwargs)

        def _history_request(self, contract, **kwargs):
            calls.append(kwargs)
            return HistoricalDataResult(
                "COMPLETE_BARS", (NS(date="2026-01-02", volume=100),), True
            )

    MarketDataClient.average_daily_volume_from_history(Owner(), "OTHER", window=20)

    assert len(calls) == 1
    assert calls[0]["durationStr"] == "20 D"
    assert calls[0]["barSizeSetting"] == "1 day"
    assert calls[0]["whatToShow"] == "TRADES"


def test_provider_lookback_is_cycle_scoped_and_resets_after_ross() -> None:
    calls: list[dict[str, object]] = []

    class Client:
        def average_daily_volume_from_history(self, contract, **kwargs):
            calls.append(kwargs)
            return (None, None)

    provider = object.__new__(IbkrScannerProvider)
    provider.market_data_client = Client()
    provider._adv20_lookback_days = 20
    provider._qualify_identity_contract = lambda identity: identity
    identity = CandidateIdentity(symbol="SCOPE", con_id=91)

    provider.get_average_daily_volume(identity, 20)
    scanner_runner._configure_provider_adv20_lookback(
        provider, policy_name="ROSS_MOMENTUM",
    )
    provider.get_average_daily_volume(identity, 20)
    scanner_runner._configure_provider_adv20_lookback(provider, policy_name="OTHER")
    provider.get_average_daily_volume(identity, 20)

    assert [call["lookback_days"] for call in calls] == [20, 35, 20]


def test_strict_daily_authority_fails_closed_without_native_provider_capability() -> None:
    policy = stock_selection_policy_for_session_phase(
        RossMomentumPolicy(), "RTH_OPEN"
    )
    runtime = scanner_runner._resolve_runtime_thresholds(policy, "RTH_OPEN")

    assert scanner_runner._gate_thresholds(
        policy,
        runtime,
        native_adv20_authority=True,
    ).ross_daily_volume is True
    assert scanner_runner._gate_thresholds(
        policy,
        runtime,
        native_adv20_authority=False,
    ).ross_daily_volume is True

    missing = _context()
    missing.update(volume_evidence=None, adv20_volume_basis=None,
                   rvol_20d=None, rvol_20d_reason="ROSS_VOLUME_EVIDENCE_MISSING")
    thresholds = _thresholds(strict=True)
    assert _evaluate_focus_gates(missing, thresholds) == "DROP_MISSING_RVOL"


@pytest.mark.parametrize("provider_lookback", [20, 35])
def test_reference_reuse_uses_cycle_scoped_provider_horizon(provider_lookback: int) -> None:
    calls: list[int] = []

    class Provider:
        source_name = "FIXTURE"
        adv20_lookback_days = provider_lookback

        def get_daily_bars(self, identity, lookback_days, **kwargs):
            calls.append(lookback_days)
            return [HistoricalDailyBar("2026-01-02", 4.0, 100)]

    resolver = CanonicalReferenceResolver()
    resolver._request_historical_daily_bars(
        Provider(),
        CandidateIdentity(symbol="SCOPE", con_id=91),
        session_label="PRE",
        reuse_intraday_lookback=True,
    )

    assert calls == [provider_lookback]


def test_daily_average_excludes_current_ny_day_and_selects_latest_twenty() -> None:
    completed = datetime(2026, 2, 10, 18, 0, tzinfo=timezone.utc)
    bars = [NS(date=(completed.date() - timedelta(days=offset)).isoformat(), volume=offset)
            for offset in range(25, 0, -1)]
    bars.append(NS(date=completed.date().isoformat(), volume=99_999))
    receipt = HistoricalDataResult(
        "COMPLETE_BARS", tuple(bars), True, completed_at_utc=completed.isoformat()
    )

    assert average_daily_bar_volume(receipt, 20, now=completed) == (10, 20)
    selected = selected_prior_daily_dates(receipt, 20, now=completed)
    assert selected == tuple(bar.date for bar in bars[5:25])
    assert completed.date().isoformat() not in selected


@pytest.mark.parametrize("duration", ["20 D", "25 D", "36 D"])
def test_adv20_receipt_rejects_nearby_or_legacy_horizons(duration: str) -> None:
    evidence, basis = _evidence(), _basis()
    basis["request_duration"] = duration
    assert ross_adv20_volume_rejection(evidence, basis) == "ROSS_RVOL_ADV20_BASIS_MISMATCH"


def test_nineteen_sessions_are_observed_but_not_authoritative() -> None:
    context = _context()
    basis = _basis(count=19)
    context.update(
        adv20_volume_basis=basis,
        avg_volume_20d=basis["average"],
        average_daily_volume_window_days=19,
    )
    assert _strict_ross_rvol_20d(context) == (None, "INCOMPLETE_ADV20")


def test_daily_249_fails_even_when_phase_and_discovery_are_high() -> None:
    context = _context(daily=2.49, phase=6.23)
    assert context["rvol_discovery"] == 10.71
    assert _evaluate_focus_gates(context, _thresholds()) == "DROP_RVOL_FOCUS"


def test_daily_five_passes_and_high_daily_cannot_be_vetoed_by_low_phase() -> None:
    assert _evaluate_focus_gates(_context(daily=5.0), _thresholds()) is None
    high_daily = _context(daily=10.0, phase=0.25)
    high_daily["rvol_discovery"] = 0.5
    assert _evaluate_focus_gates(high_daily, _thresholds()) is None


def test_missing_receipt_fails_regular_and_forced_premarket_paths() -> None:
    context = _context(session="PRE")
    context.update(
        volume_evidence=None,
        adv20_volume_basis=None,
        rvol_20d=None,
        rvol_20d_reason="ROSS_VOLUME_EVIDENCE_MISSING",
    )
    assert _evaluate_focus_gates(context, _thresholds()) == "DROP_MISSING_RVOL"
    assert not _forced_premarket_focus_eligible(context, _thresholds(), session_label="PRE")


def test_valid_daily_receipt_controls_regular_and_forced_premarket_paths() -> None:
    context = _context(daily=5.0, phase=0.25, session="PRE")
    context.update(volume=50_000, premarket_volume=50_000, avg_volume_20d=10_000)
    context["volume_evidence"].update(raw_value=50_000, shares=50_000)
    context["adv20_volume_basis"].update(average=10_000, total_shares=200_000)
    assert _evaluate_focus_gates(context, _thresholds()) is None
    context.pop("focus_drop_reason", None)
    assert _forced_premarket_focus_eligible(context, _thresholds(), session_label="PRE")

    context["adv20_volume_basis"]["request_duration"] = "20 D"
    assert _evaluate_focus_gates(context, _thresholds()) == "DROP_MISSING_RVOL"
    context.pop("focus_drop_reason", None)
    assert not _forced_premarket_focus_eligible(context, _thresholds(), session_label="PRE")


@pytest.mark.parametrize(
    ("target", "key", "value", "expected"),
    [
        ("evidence", "con_id", 999, "ROSS_VOLUME_SCOPE_MISMATCH"),
        ("evidence", "request_id", 18, "ROSS_VOLUME_REQUEST_MISMATCH"),
        ("evidence", "unit", "UNKNOWN", "ROSS_VOLUME_UNIT_UNVERIFIED"),
        ("evidence", "exchange", "NYSE", "ROSS_RVOL_ADV20_IDENTITY_MISMATCH"),
        ("evidence", "trading_class", "OTHER", "ROSS_RVOL_ADV20_IDENTITY_MISMATCH"),
        ("evidence", "local_symbol", "OTHER", "ROSS_RVOL_ADV20_IDENTITY_MISMATCH"),
        ("basis", "client_id", 72, "ROSS_RVOL_ADV20_BASIS_MISMATCH"),
        ("basis", "connection_epoch", 4, "ROSS_RVOL_ADV20_BASIS_MISMATCH"),
        ("basis", "server_version", 227, "ROSS_RVOL_ADV20_BASIS_MISMATCH"),
        ("basis", "calibration_id", "other", "ROSS_RVOL_ADV20_BASIS_MISMATCH"),
        ("basis", "request_id", 17, "ROSS_RVOL_ADV20_BASIS_MISMATCH"),
    ],
)
def test_exact_scope_request_and_units_are_required(target, key, value, expected) -> None:
    context = _context()
    context = deepcopy(context)
    context["volume_evidence" if target == "evidence" else "adv20_volume_basis"][key] = value
    assert _strict_ross_rvol_20d(context) == (None, expected)


def test_old_selected_dates_and_non_integral_or_bool_shares_are_rejected() -> None:
    context = _context()
    old_start = datetime.now(timezone.utc).date() - timedelta(days=60)
    context["adv20_volume_basis"]["selected_dates"] = tuple(
        (old_start + timedelta(days=index)).isoformat() for index in range(20)
    )
    assert _strict_ross_rvol_20d(context) == (None, "ROSS_RVOL_ADV20_DATES_MISMATCH")

    context = _context()
    context["adv20_volume_basis"]["completed_at_utc"] = (
        datetime.now(timezone.utc) + timedelta(days=1)
    ).isoformat()
    assert _strict_ross_rvol_20d(context) == (None, "ROSS_RVOL_ADV20_DATES_MISMATCH")

    context = _context()
    context["volume"] = True
    assert _strict_ross_rvol_20d(context) == (None, "ROSS_VOLUME_VALUE_MISMATCH")

    context = _context()
    context["volume_evidence"].update(raw_value=1.5, shares=1.5)
    context["volume"] = 1.5
    assert _strict_ross_rvol_20d(context) == (None, "ROSS_VOLUME_UNIT_UNVERIFIED")


@pytest.mark.parametrize(
    ("evidence_key", "basis_key"),
    [
        ("symbol", "symbol"),
        ("security_type", "sec_type"),
        ("exchange", "exchange"),
        ("currency", "currency"),
        ("primary_exchange", "primary_exchange"),
        ("trading_class", "trading_class"),
        ("local_symbol", "local_symbol"),
    ],
)
@pytest.mark.parametrize("missing", [None, ""])
def test_matching_missing_identity_fields_never_bind(
        evidence_key: str, basis_key: str, missing: object) -> None:
    context = _context()
    context["volume_evidence"][evidence_key] = missing
    context["adv20_volume_basis"]["contract_identity"][basis_key] = missing
    _ratio, reason = _strict_ross_rvol_20d(context)
    assert reason in {"ROSS_VOLUME_SOURCE_UNSUPPORTED", "ROSS_VOLUME_SCOPE_MISMATCH",
                      "ROSS_RVOL_ADV20_IDENTITY_MISMATCH"}


@pytest.mark.parametrize("session", ["PRE", "RTH_OPEN"])
@pytest.mark.parametrize(
    ("identity_changes", "eligible"),
    [
        ({}, True),
        ({"con_id": None}, False),
        ({"con_id": 123.0}, False),
        ({"con_id_is_synthetic": True}, False),
        ({"symbol": None}, False),
    ],
)
def test_strict_focus_binds_volume_to_candidate_identity(session, identity_changes, eligible):
    from ross_rvol_test_support import strict_rvol_receipts

    row = _context(session=session)
    observed = datetime.now(timezone.utc)
    evidence, basis = strict_rvol_receipts(
        symbol="ROSSX", con_id=123, shares=2_000_000, average=400_000,
        request_id=17, observed_at=observed,
    )
    row.update(volume=2_000_000, premarket_volume=2_000_000, avg_volume_20d=400_000,
               volume_evidence=evidence, adv20_volume_basis=basis,
               quote_timestamp_utc=observed.isoformat(), quote_timestamp_source="LAST_TRADE")
    row.update(identity_changes)
    thresholds = replace(_thresholds(), require_catalyst=True, require_bid_ask=True)
    assert _evaluate_focus_gates(row, thresholds) == (None if eligible else "DROP_MISSING_RVOL")
    assert row["rvol_20d"] == (5.0 if eligible else None)
    assert row["rvol_20d_reason"] == (None if eligible else "ROSS_VOLUME_SCOPE_MISMATCH")
    if session == "PRE":
        assert _forced_premarket_focus_eligible(row, thresholds, session_label=session) is eligible


def test_same_day_future_history_completion_is_rejected() -> None:
    evidence, basis = _evidence(), _basis()
    basis["completed_at_utc"] = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
    assert ross_adv20_volume_rejection(evidence, basis) == "ROSS_RVOL_ADV20_DATES_MISMATCH"


def test_exact_adv20_sum_cannot_floor_a_subthreshold_ratio_into_focus() -> None:
    context = _context(daily=4.99)
    context["volume"] = 499
    context["volume_evidence"].update(raw_value=499, shares=499)
    context["avg_volume_20d"] = 99
    context["adv20_volume_basis"].update(average=99, total_shares=1999)
    context["rvol_20d"], context["rvol_20d_reason"] = _strict_ross_rvol_20d(context)

    assert context["rvol_20d"] == pytest.approx(499 * 20 / 1999)
    assert context["rvol_20d"] < 5.0
    assert _evaluate_focus_gates(context, _thresholds()) == "DROP_RVOL_FOCUS"


def test_non_ross_focus_retains_phase_authority() -> None:
    context = _context(daily=2.49, phase=6.23)
    context.update(rvol_20d=None, rvol_20d_reason="ROSS_VOLUME_EVIDENCE_MISSING")
    assert _evaluate_focus_gates(context, _thresholds(strict=False)) is None


@pytest.mark.parametrize("session", ["PRE", "RTH_OPEN"])
@pytest.mark.parametrize(("prior_close", "expected"), [(7.0001, False), (7, True), (6.9999, True)])
def test_strict_focus_compares_gain_before_display_rounding(session, prior_close, expected):
    from ross_rvol_test_support import strict_rvol_receipts
    from src.market_data.session_pct_change import compute_session_aligned_pct_change

    row = _context(session=session)
    observed = datetime.now(timezone.utc)
    evidence, basis = strict_rvol_receipts(
        symbol="ROSSX", con_id=123, shares=2_000_000, average=400_000,
        request_id=17, observed_at=observed,
    )
    pct = compute_session_aligned_pct_change(
        session_label=session, cur_last=7.7, ref_close_rth=prior_close,
        rth_open_price=None, rth_close_price=None, ibkr_change_pct=None,
    )
    assert pct.final_pct == 10.0
    row.update(last_price=7.7, bid=7.69, ask=7.71, pct_change=pct.final_pct,
               pct_source=pct.pct_source, reference_price=pct.reference_price,
               reference_is_previous_completed_session=True, pct_change_qualification_usable=True,
               volume=2_000_000, premarket_volume=2_000_000, avg_volume_20d=400_000,
               volume_evidence=evidence, adv20_volume_basis=basis,
               quote_timestamp_utc=observed.isoformat(), quote_timestamp_source="LAST_TRADE")
    thresholds = replace(_thresholds(), min_pct_change=10.0, require_catalyst=True, require_bid_ask=True)
    assert _evaluate_focus_gates(row, thresholds) == (None if expected else "DROP_PCT_CHANGE_FOCUS")
    assert row["pct_change"] == 10.0
    if session == "PRE":
        assert _forced_premarket_focus_eligible(row, thresholds, session_label=session) is expected


def test_watch_fifteen_can_compete_but_only_five_daily_leaders_reach_focus() -> None:
    thresholds = _thresholds()
    watch = []
    for index in range(15):
        daily = 6.0 if index < 5 else 2.49
        row = _context(daily=daily, phase=10.71)
        row["symbol"] = f"R{index:02d}"
        row["volume_evidence"] = dict(row["volume_evidence"], symbol=row["symbol"])
        row["adv20_volume_basis"] = deepcopy(row["adv20_volume_basis"])
        row["adv20_volume_basis"]["contract_identity"]["symbol"] = row["symbol"]
        row["rvol_20d"], row["rvol_20d_reason"] = _strict_ross_rvol_20d(row)
        assert _evaluate_watchlist_gates(row, thresholds) is None
        watch.append(row)

    focus = [row for row in watch if _evaluate_focus_gates(row, thresholds) is None]
    assert [row["symbol"] for row in focus] == [f"R{index:02d}" for index in range(5)]
    assert all("intent" not in row and "order" not in row for row in watch)


def test_three_engine_scan_keeps_manual_watch_and_separates_focus():
    from src.strategies.ross_momentum.three_engine_replay import Selection

    s = Selection()
    stock = CandidateIdentity("ROSSX", con_id=123, currency="USD")
    other = CandidateIdentity("ROSSX", con_id=999, currency="USD")
    s.pin("ROSSX", lambda _: [other])
    s.scan([(stock, _context(daily=6.0))], _thresholds())
    assert s.focus == (stock,)
    assert s.sources(other) == {"manual"}
    dropped = s.scan([(stock, _context(daily=2.49))], _thresholds())
    assert dropped[stock.key] == "DROP_RVOL_FOCUS"
    assert s.watch == (stock,) and not s.focus
    assert s.scan([(other, _context())], _thresholds()) == {other.key: "CONTRACT_MISMATCH"}
    assert not s.watch and s.sources(other) == {"manual"}


@pytest.mark.parametrize("gate", ["allow", "startup", "recovery", "daily", "risk", "external", "manual", "services", "breaker", "mismatch", "callback"])
def test_ross_orchestrator_sim_cycle_gates_and_ownership(monkeypatch, gate, tmp_path):
    from src.core import orchestrator as core
    from src.risk.risk_engine import SimulationRiskAssessment
    from src.strategies.common.candles.candle_types import Candle
    from src.strategies.ross_momentum.three_engine_replay import ReplayQuote, RossSimFrame

    stock = CandidateIdentity("ROSSX", con_id=123, currency="USD")
    now = int(datetime(2026, 12, 18, 14, 40, tzinfo=timezone.utc).timestamp())

    def stamp(t):
        return datetime.fromtimestamp(t, timezone.utc)

    def history(identity, frames):
        expected = ("1m", "10s") if current == now else ("1m", "10s", "5m")
        assert identity == stock and frames == expected
        bars = [Candle(o, h, low, c, 1000, stamp(now - 50 + 10 * i))
                for i, (o, h, low, c) in enumerate([
                    (3., 3.08, 3., 3.05), (3.05, 3.2, 3.05, 3.19),
                    (3.19, 3.30, 3.18, 3.29), (3.29, 3.30, 3.24, 3.26),
                    (3.27, 3.28, 3.25, 3.26)])]
        if current > now:
            bars.append(Candle(3.26, 3.32, 3.25, 3.31, 2000, stamp(now)))
        minutes = [Candle(3., 3.05, 2.98, 3.02, 5000, stamp(now - n * 60))
                   for n in range(25, 0, -1)]
        return stock, "RTH_OPEN", stamp(current), {"10s": bars, "1m": minutes}

    current = now

    def feed():
        from ross_rvol_test_support import strict_rvol_receipts
        row = _context(daily=6.0)
        evidence, basis = strict_rvol_receipts(
            symbol=stock.symbol, con_id=stock.con_id, shares=600, average=100,
            request_id=17, observed_at=stamp(current),
        )
        row.update(volume_evidence=evidence, adv20_volume_basis=basis,
                   quote_timestamp_utc=stamp(current).isoformat(), quote_timestamp_source="LAST_TRADE")
        rows = ((stock, row),) if current <= now + 10 else ()
        row.update(last_price=3.30, bid=3.29, ask=3.31)
        quote = ReplayQuote(stock, 332 if gate == "mismatch" else 331,
                            stamp(current), stamp(current), "LAST_TRADE")
        if gate in {"callback", "services", "breaker"}:
            at = stamp(current) + timedelta(milliseconds=137)
            receipt = dict(symbol=stock.symbol, con_id=stock.con_id, request_id=17,
                           bid=3.29, ask=3.31, last=3.30, raw_volume="600",
                           last_trade_epoch=str(current), market_data_type=1,
                           requested_utc=stamp(current), frozen_utc=at)
            for name in ("bid", "ask", "last", "raw_volume", "last_trade_epoch", "market_data_type"):
                receipt[name + "_received_utc"] = at
            receipt["raw_volume_received_utc"] = stamp(current)
            return RossSimFrame(current, rows, replace(_thresholds(), run_mode="SIM"), {},
                                {stock: (now + 20, 332, 100)} if current == now else {},
                                decision_at=at, first_complete={stock: receipt})
        manual = gate == "manual"
        return RossSimFrame(current, () if manual else rows, replace(_thresholds(), run_mode="SIM"),
                            {stock: quote}, {stock: (now + 20, 332, 100)} if current == now else {},
                            manual_rows=rows if manual else ())

    calls = []

    def assess(intent, *, assessed_at, exposure):
        calls.append(intent)
        assert intent.strategy_name == "RossMomentumStrategy"
        assert (intent.gap_percent, intent.rvol, intent.float_millions) == (18., 6., 8.)
        assert intent.tick == 2 and intent.synthetic and intent.entry_price == 3.32
        assert assessed_at == stamp(current) + timedelta(milliseconds=137 if gate == "callback" else 0)
        assert exposure.occupied_slots == 0
        return SimulationRiskAssessment(gate != "risk", 7, ("risk",) if gate == "risk" else ())

    owner = object.__new__(CoreOrchestrator)
    owner.run_mode = core.RunMode.SIM
    owner.runtime_mode_manager = NS(resolved_mode=owner.run_mode)
    owner.selected_strategy_key = owner.primary_strategy_key = "ross_momentum"
    owner._enabled_strategy_keys = lambda: ["ross_momentum"]
    owner._paper_release = None
    owner._stop_requested_at_boundary = lambda stage: False
    owner._trace_event = lambda *args: None
    owner.trade_registry = NS(snapshot=lambda: ())
    owner.trade_management_engine = NS(snapshot_positions=lambda: {"external": 1} if gate == "external" else {})
    from src.core.daily_risk_governor import DailyRiskGovernor
    owner.daily_risk_governor = DailyRiskGovernor()
    owner.risk_engine = NS(assess_simulated_trade_intent=assess)
    owner.execution_engine = NS(startup_recovery_complete=lambda: gate != "startup")
    owner._autonomous_recovery_allows_new_entries = lambda **kwargs: gate != "recovery"
    owner._daily_risk_allows_new_entries = lambda **kwargs: gate != "daily"
    if gate in {"services", "breaker"}:
        from src.risk import risk_engine as risk
        from src.strategies.ross_momentum import ross_momentum_risk_overlay as overlay
        from src.execution.autonomous_recovery_authority import AutonomousRecoveryAuthority
        from src.core import daily_risk_governor as daily

        # Control the fixture policy, leaving the actual decision services intact.
        settings = dict(RUN_MODE_EFFECTIVE="SIM", RISK_MAX_POSITION_SIZE=1,
                        RISK_MAX_OPEN_POSITIONS=5, RISK_MAX_TOTAL_EXPOSURE_PCT=15,
                        LIFECYCLE_MANUAL_KILL_SWITCH=False, RISK_STRATEGY_LIMITS={},
                        ROSS_RISK_MIN_GAP=10, ROSS_RISK_MAX_GAP=100,
                        ROSS_RISK_FLOAT_CEILING=20, ROSS_RISK_RVOL_FLOOR=5,
                        ROSS_RISK_CONFIDENCE_FLOOR=0.5, ROSS_RISK_COOLDOWN_TICKS=2,
                        ROSS_RISK_MAX_ATTEMPTS_PER_SYMBOL=3, DAILY_RISK_MAX_LOSS_AMOUNT=1,
                        DAILY_RISK_GOVERNOR_ENABLED=True, DAILY_RISK_TIMEZONE="America/New_York")
        base = risk.get_config
        monkeypatch.setattr(risk, "get_config", lambda k: settings[k] if k in settings else base(k))
        monkeypatch.setattr(overlay, "get_config", settings.__getitem__)
        monkeypatch.setattr(daily, "get_config", settings.get)
        monkeypatch.setattr(risk, "get_risk_account_equity", lambda: 10000)
        monkeypatch.setattr(risk, "get_default_capital", lambda: 400)
        monkeypatch.setattr(risk, "get_config_max_position_pct", lambda: .1)
        monkeypatch.setattr(risk, "get_risk_profile_name", lambda: "MICRO")
        monkeypatch.delenv("LIFECYCLE_MANUAL_KILL_SWITCH", raising=False)
        owner.risk_engine = risk.RiskEngine()
        owner.trade_registry = owner.risk_engine.trade_registry
        owner.event_collector = owner.risk_engine.event_collector
        owner.stop_controller = owner.risk_engine.stop_controller
        owner.trade_lifecycle_engine = owner.storage_engine = None
        owner.autonomous_recovery_authority = AutonomousRecoveryAuthority()
        owner._trace_halt = lambda **kwargs: None
        del owner._autonomous_recovery_allows_new_entries
        del owner._daily_risk_allows_new_entries
        if gate == "breaker":
            owner.stop_controller.trip_breaker("P01_TEST", "SIM veto", "test")
    owner._handle_fault = lambda exc: pytest.fail(str(exc))
    original = core.get_config
    monkeypatch.setattr(core, "get_config", lambda key: "SIM" if key == "RUN_MODE_EFFECTIVE" else original(key))
    for mode in (core.RunMode.PAPER, core.RunMode.LIVE, core.RunMode.READ_ONLY):
        owner.run_mode = mode
        with pytest.raises(RuntimeError):
            owner.configure_ross_sim(cash_cents=40000, history=history, next_frame=feed)
    owner.run_mode = core.RunMode.SIM
    session = owner.configure_ross_sim(cash_cents=40000, history=history, next_frame=feed)
    if gate == "manual":
        session.selection.pin(stock.symbol, lambda _: [stock])
    session.account.start_trading(stock)
    assert owner.run_once()
    assert stock in session.pending and not calls
    current += 10
    assert owner.run_once()
    if gate in {"services", "breaker"}:
        from src.models.risk_decision import CIRCUIT_BREAKER_TRIPPED

        assert not owner.autonomous_recovery_authority.last_decision.blocks_new_entries
        assert not owner.daily_risk_governor.last_decision.blocks_new_entries
        if gate == "breaker":
            assert not session.account.trades
            assert CIRCUIT_BREAKER_TRIPPED in next(iter(session.last_decisions.values()))
        else:
            key, = session.account.trades
            assert session.account.trades[key].grant == 1
            assert session.account.fill(key, stock, "entry", 1, 331, 5)
            assert session.account.reconcile(key, stock, 1, 0, 1, verified=True)
            assert session.account.exit_and_end(key) == 1
            assert session.account.fill(key, stock, "exit", -1, 231, 5)
            assert session.account.reconcile(key, stock, 0, 0, 0, verified=True)
            assert not owner._daily_risk_allows_new_entries(cycle_started_at=stamp(current))
            assert owner.daily_risk_governor.last_decision.realized_pnl == -1.10
        # Restart with fresh services. Neither a latched breaker nor the realized
        # loss can disappear when the old service objects are discarded.
        path = tmp_path / "account.json"
        digest = session.account.save_and_disconnect(path)
        fresh = object.__new__(CoreOrchestrator)
        fresh._current_cycle_id = None
        for name in ("run_mode", "runtime_mode_manager", "selected_strategy_key", "primary_strategy_key",
                     "_enabled_strategy_keys", "_paper_release", "_stop_requested_at_boundary",
                     "_trace_event", "_trace_halt", "trade_management_engine", "execution_engine",
                     "trade_lifecycle_engine", "storage_engine"):
            setattr(fresh, name, getattr(owner, name))
        fresh.risk_engine = risk.RiskEngine()
        fresh.trade_registry = fresh.risk_engine.trade_registry
        fresh.event_collector = fresh.risk_engine.event_collector
        fresh.stop_controller = fresh.risk_engine.stop_controller
        fresh.daily_risk_governor = DailyRiskGovernor()
        fresh.autonomous_recovery_authority = AutonomousRecoveryAuthority()
        resumed = fresh.configure_ross_sim(cash_cents=40000, history=history, next_frame=feed,
                                         recovery=dict(path=path, digest=digest, snapshots={}))
        assert not resumed.account.armed and resumed.account.risk_tick == 2
        assert resumed.account.risk is fresh.risk_engine
        if gate == "breaker":
            assert resumed.account.recovery_only
        else:
            assert not resumed.account.recovery_only
            assert not fresh._daily_risk_allows_new_entries(cycle_started_at=stamp(current))
            assert fresh.daily_risk_governor.last_decision.realized_pnl == -1.10
            assert fresh._daily_risk_allows_new_entries(cycle_started_at=stamp(current + 86400))
        return
    if gate == "mismatch":
        assert session.rejected[stock.key] == "ROSS_SIM_QUOTE_MISMATCH"
        assert stock not in session.selection.risk_facts
    assert len(calls) == int(gate in {"allow", "manual", "risk", "callback"})
    assert len(session.account.trades) == int(gate in {"allow", "manual", "callback"})
    if gate == "manual":
        assert not session.selection.watch and not session.selection.focus
    if gate == "risk":
        assert list(session.last_decisions.values()) == [("risk",)]
    if gate == "allow":
        key, = session.account.trades
        assert session.account.trades[key].grant == 7
        assert session.account.fill(key, stock, "partial", 3, 331)
        assert session.account.reconcile(key, stock, 3, 4, 3, verified=True)
        current += 10
        assert owner.run_once()
        assert not session.selection.focus
        assert session.account.trades[key].covered == 3
        assert session.account.trades[key].pending == 4
        with pytest.raises(RuntimeError):
            owner.configure_ross_sim(cash_cents=40000, history=history, next_frame=feed)


def test_replay_clock_is_sim_only_and_rejects_bad_times():
    from ross_rvol_test_support import strict_rvol_receipts
    from src.strategies.ross_momentum.three_engine_replay import Selection

    s = Selection()
    stock = CandidateIdentity("ROSSX", con_id=123, currency="USD")
    now = datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)
    sim = replace(_thresholds(), run_mode="SIM")
    for mode in ("LIVE", "PAPER", "READ_ONLY"):
        with pytest.raises(ValueError):
            _evaluate_focus_gates({}, replace(sim, run_mode=mode), sim_clock=now)
        with pytest.raises(ValueError):
            _evaluate_watchlist_gates({}, replace(sim, run_mode=mode), sim_clock=now)
    for seconds in (0, 1, -86400):
        row = _context(daily=6.)
        evidence, basis = strict_rvol_receipts(
            symbol=stock.symbol, con_id=123, shares=600, average=100, request_id=17,
            observed_at=now + timedelta(seconds=seconds),
        )
        row.update(volume_evidence=evidence, adv20_volume_basis=basis,
                   quote_timestamp_utc=now.isoformat(), quote_timestamp_source="LAST_TRADE")
        s.scan([(stock, row)], sim, sim_clock=now)
        assert bool(s.focus) == (seconds == 0)
        assert (stock in s.risk_facts) == (seconds == 0)
        row["quote_timestamp_utc"] = (now + timedelta(seconds=5)).isoformat()
        s.scan([(stock, row)], sim, sim_clock=now)
        assert not s.focus and not s.risk_facts
