"""Ross READ_ONLY diagnostic volume cannot be fabricated into Watch 15 / Focus 5."""

from __future__ import annotations

from dataclasses import replace
from math import inf, nan
from typing import Any

import pytest

from src.config.config_resolver import set_config_overrides
from src.scanner import scanner_runner
from src.scanner.scanner_contract import scanner_request_from_policy
from src.strategies.ross_momentum.strategy_policy import RossMomentumPolicy
from test_ross_pr3_watchlist_focus_proof import _ControlledProvider


_IBKR_UNSET_DECIMAL = 2**127 - 1
_VALID_SYMBOLS = [f"VAL{index:02d}" for index in range(15)]
_INVALID_RAW_VALUES = {
    "BADTRUE": True,
    "BADFALSE": False,
    "BADNEG": -1,
    "BADNAN": nan,
    "BADPINF": inf,
    "BADNINF": -inf,
    "BADTEXT": "9000000",
    "BADSENT": _IBKR_UNSET_DECIMAL,
    "BADROUND": float(_IBKR_UNSET_DECIMAL),
    "BADHUGE": _IBKR_UNSET_DECIMAL + 1,
}


class _DiagnosticVolumeProvider(_ControlledProvider):
    def get_intraday_stats(self, symbol):
        stats = super().get_intraday_stats(symbol)
        scope = self._rows[symbol].get("scope")
        if not scope:
            return stats
        return replace(stats, historical_end_received=True, adv20_volume_basis=dict(
            scope, request_id=scope["con_id"] + 100, basis="IBKR_RTH_TRADES_DAILY",
            end_received=True, average=100000, sample_count=20))

    def get_quote(self, symbol: str):
        quote = super().get_quote(symbol)
        row = self._rows[symbol.upper()]
        if "scope" in row:
            from src.ibkr.sdk_profile import OFFICIAL_SDK_VERSION
            scope = row["scope"]
            tick = dict(scope, symbol=symbol, sdk_distribution=OFFICIAL_SDK_VERSION,
                        source="IBKR_NATIVE_TICK_SIZE", session_basis="IBKR_CURRENT_TRADING_DAY_CUMULATIVE",
                        security_type="STK", currency="USD", primary_exchange="NASDAQ", tick_type=8,
                        market_data_status="LIVE", raw_value=row["raw_value"], shares=row["raw_value"],
                        unit_source="TWS_WATCHLIST_SHARE_COMPARISON", scanner_session="RTH_OPEN",
                        market_timestamp_utc=quote.timestamp_utc, received_at_utc=quote.timestamp_utc,
                        request_id=scope["con_id"])
            return replace(quote, request_id=tick["request_id"], volume_evidence=tick)
        return replace(
            quote,
            volume_evidence=row.get("volume_evidence", {
                "raw_value": row["raw_value"],
                "unit": "UNKNOWN",
            }),
        )


@pytest.fixture(autouse=True)
def _reset_runtime() -> None:
    scanner_runner.reset_scanner_runtime_state(clear_persistent_provider=True)
    set_config_overrides({})
    yield
    scanner_runner.reset_scanner_runtime_state(clear_persistent_provider=True)
    set_config_overrides({})


def _row(symbol: str, raw_value: Any, *, invalid_peer: bool = False) -> dict[str, Any]:
    return {
        "symbol": symbol,
        # Malformed peers otherwise have the strongest price/float opportunity.
        "last": 9.0 if invalid_peer else 7.0,
        "prev_close": 5.0,
        "bid": 8.99 if invalid_peer else 6.99,
        "ask": 9.01 if invalid_peer else 7.01,
        "volume": 9_000_000,
        "raw_value": raw_value,
        "avg_volume": 100_000,
        "float_shares": 1_000_000 if invalid_peer else 8_000_000,
    }


def _policy():
    return replace(
        RossMomentumPolicy().stock_selection,
        top_gainers_n=50,
        max_symbols_per_cycle=50,
        watchlist_limit_k=15,
        focus_limit_m=5,
        require_catalyst=False,
        session_allowlist=("PRE", "REG", "RTH_OPEN", "RTH_MID", "RTH_LATE", "AH", "OVN"),
        ranking_intent="ROSS_MOMENTUM_STOCK_SELECTION",
    )


@pytest.mark.parametrize(
    "raw_value",
    [
        True,
        False,
        -1,
        nan,
        inf,
        -inf,
        "100000",
        _IBKR_UNSET_DECIMAL,
        float(_IBKR_UNSET_DECIMAL),
        _IBKR_UNSET_DECIMAL + 1,
    ],
)
def test_invalid_readonly_raw_volume_never_becomes_a_diagnostic_metric(raw_value) -> None:
    set_config_overrides({"RUN_MODE": "READ_ONLY"})
    symbol = "BOUNDARY"
    provider = _DiagnosticVolumeProvider([_row(symbol, raw_value, invalid_peer=True)])

    context = scanner_runner._build_symbol_context(
        provider,
        symbol,
        "RTH_OPEN",
        float_cache={
            symbol: {
                "float_value": 1_000_000,
                "float_source": "SYNTHETIC_TEST",
                "float_asof": "2026-12-17T00:00:00+00:00",
            }
        },
    )

    assert context is not None
    assert context["volume"] is None
    assert context["scanner_rvol"] is None
    assert "VOLUME_UNIT_UNVERIFIED" in context["data_quality_flags"]
    assert "MISSING_VOLUME" in context["data_quality_flags"]
    assert scanner_runner.READ_ONLY_VOLUME_DIAGNOSTIC not in context["data_quality_flags"]


@pytest.mark.parametrize("volume_evidence", [[], object()])
def test_non_mapping_volume_evidence_fails_closed_without_crashing(volume_evidence) -> None:
    set_config_overrides({"RUN_MODE": "READ_ONLY"})
    symbol = "NONMAP"
    row = _row(symbol, 150_000)
    row["volume_evidence"] = volume_evidence
    provider = _DiagnosticVolumeProvider([row])

    context = scanner_runner._build_symbol_context(
        provider,
        symbol,
        "RTH_OPEN",
        float_cache={symbol: {"float_value": 8_000_000, "float_source": "SYNTHETIC_TEST"}},
    )

    assert context is not None
    assert context["volume"] is None
    assert context["scanner_rvol"] is None
    assert scanner_runner.READ_ONLY_VOLUME_DIAGNOSTIC not in context["data_quality_flags"]


def test_valid_readonly_raw_volume_remains_diagnostic_and_execution_ineligible() -> None:
    set_config_overrides({"RUN_MODE": "READ_ONLY"})
    symbol = "VALID"
    provider = _DiagnosticVolumeProvider([_row(symbol, 1_500_000)])

    context = scanner_runner._build_symbol_context(
        provider,
        symbol,
        "RTH_OPEN",
        float_cache={symbol: {"float_value": 8_000_000, "float_source": "SYNTHETIC_TEST"}},
    )

    assert context is not None
    assert context["volume"] == 1_500_000.0
    assert context["scanner_rvol"] == 37.5
    assert "VOLUME_UNIT_UNVERIFIED" in context["data_quality_flags"]
    assert scanner_runner.READ_ONLY_VOLUME_DIAGNOSTIC in context["data_quality_flags"]
    assert context["execution_eligible"] is False


@pytest.mark.parametrize("verified", [False, True])
def test_invalid_volume_leaders_cannot_displace_valid_watch15_or_focus5(monkeypatch, verified) -> None:
    set_config_overrides({
        "RUN_MODE": "READ_ONLY",
        "NEWS_ENABLED": False,
        "ROSS_VALIDATION_OVERRIDE_ENABLED": False,
    })
    invalid_rows = [
        _row(symbol, raw, invalid_peer=True)
        for symbol, raw in _INVALID_RAW_VALUES.items()
    ]
    valid_rows = [
        _row(symbol, 2_000_000 - index * 50_000)
        for index, symbol in enumerate(_VALID_SYMBOLS)
    ]
    rows = invalid_rows + valid_rows
    provider = _DiagnosticVolumeProvider(rows)
    if verified:
        provider.last_scan_details = {}
        for cid, row in enumerate(valid_rows, 1):
            provider.last_scan_details[row["symbol"]] = {"conId": cid}
            row["volume"] = row["raw_value"]
            row["scope"] = dict(con_id=cid, client_id=71, connection_epoch=1, server_version=226,
                                unit="SHARES", calibration_id=str(cid))
    seeded_float_cache = {
        row["symbol"]: {
            "float_value": row["float_shares"],
            "float_source": "SYNTHETIC_TEST",
            "float_asof": "2026-12-17T00:00:00+00:00",
        }
        for row in rows
    }
    monkeypatch.setattr(
        scanner_runner,
        "_bootstrap_float_cache",
        lambda symbols, _provider: {symbol: seeded_float_cache[symbol] for symbol in symbols},
    )
    policy = _policy()

    payload = scanner_runner.run_scanner_cycle(
        mode="READONLY",
        policy=policy,
        scanner_request=scanner_request_from_policy(policy, strategy_name="ross_momentum"),
        provider=provider,
        forced_session_label="RTH_OPEN",
        forced_session_source="WATCH15_FOCUS5_VOLUME_BOUNDARY_TEST",
    )

    assert payload["watchlist_k_symbols"] == _VALID_SYMBOLS
    assert payload["focus_m_symbols"] == (_VALID_SYMBOLS[:5] if verified else [])
    assert set(payload["focus_m_symbols"]).issubset(payload["watchlist_k_symbols"])
    assert payload["diagnostics"]["scanner_contract"]["contract_valid"] is True

    invalid_symbols = set(_INVALID_RAW_VALUES)
    assert invalid_symbols.isdisjoint(payload["watchlist_k_symbols"])
    assert invalid_symbols.isdisjoint(payload["focus_m_symbols"])

    metrics = {row.symbol: row for row in payload["candidate_metrics"]}
    for symbol in _VALID_SYMBOLS:
        metric = metrics[symbol]
        if verified:
            assert scanner_runner.READ_ONLY_VOLUME_DIAGNOSTIC not in metric.data_quality_flags
            continue
        assert scanner_runner.READ_ONLY_VOLUME_DIAGNOSTIC in metric.data_quality_flags
        assert metric.execution_eligible is False

    assert not any(key in payload for key in ("intents", "risk_approvals", "orders"))
