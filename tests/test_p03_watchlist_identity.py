import pytest

from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from test_p03_veto_fidelity import NOW, calm, candidate, config


@pytest.fixture
def dispatch(monkeypatch, config):
    monkeypatch.setattr("src.strategies.mean_reversion.strategy.build_market_regime_facts", lambda _: calm())
    set_config_overrides({
        "SELECTED_STRATEGY": "mean_reversion", "RUN_MODE": "SIM",
        "MEAN_REVERSION_STRATEGY_ENABLED": True, "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
        "SCANNER_DATA_SOURCE": "IBKR", "SESSION_PHASE_OVERRIDE": "",
        "LIVE_EXECUTION_PROBE_MODE": False,
    })
    runner = StrategyRunner()

    def run(rows):
        return runner.process(
            strategy_key="mean_reversion", watchlist=rows, snapshots={}, session_label="RTH",
            session_phase="RTH_MID", timestamp_utc=NOW.isoformat(), mode=RunMode.SIM,
        )

    return run


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(("changes", "reason"), [
    ({"con_id": 123, "hod": 110.25}, "DUPLICATE_WATCHLIST_SYMBOL"),
    ({"symbol": " mrv ", "con_id": 124}, "DUPLICATE_WATCHLIST_SYMBOL"),
    ({"symbol": "ALIAS", "con_id": 123}, "DUPLICATE_WATCHLIST_CONTRACT"),
    ({"con_id": 123}, "DUPLICATE_WATCHLIST_SYMBOL"),
])
def test_p03_skips_ambiguous_rows_and_keeps_the_next_scan_eligible(dispatch, capsys, reverse, changes, reason):
    first = candidate(con_id=123, hod=110., lod=109.)
    second = candidate(**({"hod": 110., "lod": 109.} | changes))
    peer = candidate(symbol="NEXT", con_id=125)
    rows = [second, peer, first] if reverse else [first, peer, second]

    assert [intent.symbol for intent in dispatch(rows)] == ["NEXT"]
    assert capsys.readouterr().out.count(reason) == 2
    intent, = dispatch([first])
    assert intent.symbol == "MRV"
    assert intent.stop_loss_price == 110.75


@pytest.mark.parametrize("bad_id", [True, 1.0, "1", [], {}])
def test_p03_only_counts_valid_contract_ids_and_keeps_symbol_only_rows(dispatch, bad_id):
    rows = [
        candidate(symbol="BAD", con_id=bad_id),
        candidate(symbol="VALID", con_id=1),
        candidate(symbol="LEGACY_ONE", con_id=None),
        candidate(symbol="LEGACY_TWO", con_id=None),
    ]
    assert [intent.symbol for intent in dispatch(rows)] == ["VALID", "LEGACY_ONE", "LEGACY_TWO"]
