from dataclasses import asdict
from types import SimpleNamespace

import pytest

from src.core.trade_outcome_factory import TradeOutcomeFactory
from src.performance.strategy_performance import StrategyPerformanceTracker


@pytest.mark.parametrize("exit_price,net", [(10.5, .47), (10.02, -.01), (10.03, 0.)])
def test_ross_factory_outcome_keeps_net_and_counts_fee_once(exit_price, net):
    execution = SimpleNamespace(symbol="TEST", direction="LONG", quantity=1, entry_price=10.,
                                exit_price=exit_price, commission=.03)
    outcome = TradeOutcomeFactory.from_execution_result(execution, "ross_momentum", "MOMENTUM")
    tracker = StrategyPerformanceTracker()
    tracker.record_trade_close(asdict(outcome))
    row, = tracker.snapshot()
    assert row.net_pnl == pytest.approx(net)
    assert row.gross_pnl == pytest.approx(exit_price - 10)
    assert row.total_commissions == pytest.approx(.03)
    assert (row.wins, row.losses, row.flats) == (net > 0, net < 0, net == 0)


def test_net_only_and_legacy_gross_inputs():
    tracker = StrategyPerformanceTracker()
    tracker.record_trade_close({"strategy_name": "ross_momentum", "net_realised_pnl": .08, "commission": .02})
    tracker.record_trade_close({"strategy_name": "ross_momentum", "pnl": .01, "commission": .02})
    row, = tracker.snapshot()
    assert row.net_pnl == pytest.approx(.07)
    assert row.gross_pnl == pytest.approx(.11)
    assert (row.wins, row.losses, row.flats) == (1, 1, 0)


@pytest.mark.parametrize("bad", [{}, {"net_realised_pnl": True}, {"net_realised_pnl": "NaN"},
                                  {"pnl": 1, "commission": float("inf")}])
def test_bad_close_does_not_create_performance(bad):
    tracker = StrategyPerformanceTracker()
    tracker.record_trade_close(bad)
    assert tracker.snapshot() == []


@pytest.mark.parametrize("gross_key", ["gross_realised_pnl", "realised_pnl", "pnl"])
@pytest.mark.parametrize("fee", [.006, .014])
def test_gross_only_close_matches_factory_net_at_subcent_fees(gross_key, fee):
    execution = SimpleNamespace(symbol="TEST", direction="LONG", quantity=1, entry_price=10.,
                                exit_price=10.01, commission=fee)
    outcome = TradeOutcomeFactory.from_execution_result(execution, "ross_momentum", "MOMENTUM")
    tracker = StrategyPerformanceTracker()
    tracker.record_trade_close({"strategy_name": "ross_momentum", gross_key: .01, "commission": fee})
    row, = tracker.snapshot()
    assert row.net_pnl == outcome.net_realised_pnl == 0.
    assert row.total_commissions == fee
    assert (row.wins, row.losses, row.flats) == (0, 0, 1)

def test_consistent_explicit_close_remains_shared_across_strategies():
    tracker = StrategyPerformanceTracker()
    tracker.record_trade_close({
        "strategy_name": "statistical_intraday_momentum",
        "gross_realised_pnl": 1.0,
        "net_realised_pnl": .97,
        "commission": .03,
    })
    row, = tracker.snapshot()
    assert row.strategy_name == "statistical_intraday_momentum"
    assert row.gross_pnl == pytest.approx(1.0)
    assert row.net_pnl == pytest.approx(.97)
    assert row.total_commissions == pytest.approx(.03)
    assert (row.wins, row.losses, row.flats) == (1, 0, 0)


@pytest.mark.parametrize("gross,net,commission", [
    (100., 1., 1.),
    (1., .98, .03),
])
def test_contradictory_explicit_close_is_rejected(gross, net, commission):
    tracker = StrategyPerformanceTracker()
    tracker.record_trade_close({
        "strategy_name": "ross_momentum",
        "gross_realised_pnl": gross,
        "net_realised_pnl": net,
        "commission": commission,
    })
    assert tracker.snapshot() == []
