
import pytest
from quote_fixtures import install_synthetic_broker_quotes


@pytest.fixture(autouse=True)
def explicit_synthetic_broker_quotes(monkeypatch):
    install_synthetic_broker_quotes(monkeypatch)

from dataclasses import replace

from src.config.config_resolver import set_config_overrides

from src.scanner.contracts import StockSelectionPolicy
from src.scanner.scanner_runner import run_scanner_cycle
from src.strategies.ross_momentum.strategy_policy import RossMomentumPolicy


def _to_scanner_policy(stock_policy) -> StockSelectionPolicy:
    return stock_policy


@pytest.mark.parametrize("session", ["RTH_OPEN", "OVN"])
def test_scanner_policy_limits_applied_in_teaching_mode(session, monkeypatch):
    monkeypatch.setenv("ENABLE_OVN_TRADING", "true")
    set_config_overrides(
        {
            "RUN_MODE": "PAPER",
            "SCANNER_DATA_SOURCE": "MOCK",
            "ROSS_VALIDATION_OVERRIDE_ENABLED": True,
        }
    )
    base_policy = RossMomentumPolicy()
    tuned_stock_policy = replace(
        base_policy.stock_selection,
        watchlist_limit_k=3,
        focus_limit_m=2,
        top_gainers_n=5,
        float_max_millions=50_000.0,
        session_allowlist=("PRE", "REG", "AFTER", "OVN"),
    )
    tuned_policy = replace(base_policy, stock_selection=tuned_stock_policy)
    scanner_policy = _to_scanner_policy(tuned_policy.stock_selection)

    try:
        payload = run_scanner_cycle(mode="READONLY", policy=scanner_policy,
                                    forced_session_label=session)
    finally:
        set_config_overrides({})

    assert len(payload["watchlist_k"]) == 3
    assert len(payload["focus_m"]) <= 2
    assert len(payload["focus_m_symbols"]) <= 2
    if session == "OVN":
        assert not payload["focus_m"]
    else:
        assert payload["focus_m"]


def test_scanner_keeps_top_k_and_drops_only_below_watchlist_rank():
    set_config_overrides(
        {
            "RUN_MODE": "PAPER",
            "SCANNER_DATA_SOURCE": "MOCK",
            "ROSS_VALIDATION_OVERRIDE_ENABLED": True,
        }
    )
    base_policy = RossMomentumPolicy()
    tuned_stock_policy = replace(
        base_policy.stock_selection,
        watchlist_limit_k=15,
        focus_limit_m=5,
        top_gainers_n=50,
        max_symbols_per_cycle=50,
        session_allowlist=("PRE", "REG", "AFTER", "OVN"),
    )
    scanner_policy = _to_scanner_policy(tuned_stock_policy)

    try:
        payload = run_scanner_cycle(mode="SIM", policy=scanner_policy)
    finally:
        set_config_overrides({})

    raw_n = payload.get("raw_universe_count", payload["topn_count"])
    gated_n = payload.get("gated_survivors_count", payload["survivors_count"])
    watchlist_n = payload.get("watchlist_count", len(payload.get("watchlist_k", [])))
    focus_n = payload.get("focus_count", len(payload.get("focus_m", [])))

    assert raw_n == scanner_policy.top_gainers_n
    assert gated_n <= raw_n
    assert watchlist_n <= scanner_policy.watchlist_limit_k
    assert focus_n <= scanner_policy.focus_limit_m
    assert payload["survivors_count"] == gated_n

    watchlist_symbols = set(payload.get("watchlist_k_symbols", []))
    focus_symbols = payload.get("focus_m_symbols", [])
    assert len(focus_symbols) <= scanner_policy.focus_limit_m
    assert set(focus_symbols).issubset(watchlist_symbols)
