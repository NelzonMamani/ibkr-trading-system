"""Regression for the authoritative global kill switch, without broker/replay fixtures."""
from datetime import datetime, timezone
from types import SimpleNamespace
from decimal import Decimal
import pytest

from src.models.data_models import TradeIntent
from src.risk import risk_engine
from src.risk.risk_engine import RiskEngine, SimulationRiskExposure


@pytest.fixture
def engine(monkeypatch):
    # Only the real risk evaluation path is exercised, never routing.
    monkeypatch.setenv('RUN_MODE', 'SIM')
    monkeypatch.setenv('EXECUTION_ENABLED', 'false')
    monkeypatch.setenv('RISK_PROFILE', 'MICRO')
    monkeypatch.setenv('LIFECYCLE_MANUAL_KILL_SWITCH', '0')
    original = risk_engine.get_config
    overrides = {'RUN_MODE_EFFECTIVE': 'SIM', 'EXECUTION_ENABLED_EFFECTIVE': False,
                 'LIFECYCLE_MANUAL_KILL_SWITCH': False, 'RISK_PROFILE': 'MICRO'}
    monkeypatch.setattr(risk_engine,'get_config',lambda name,*args,**kw:
                        overrides[name] if name in overrides else original(name,*args,**kw))
    return RiskEngine()


def intent():
    value = TradeIntent(symbol='TEST', direction='LONG', strategy_name='RossMomentumStrategy',
                        confidence=0.95, rationale='kill-switch regression', decision_id='kill-switch-test',
                        trader_type='MOMENTUM', tick=1, gap_percent=20,
                        rvol=8, float_millions=4, synthetic=True,
                        setup_family_id='BULL_FLAG', pattern_name='BULL_FLAG',
                        stop_loss_price=3.95, invalidation_level=3.95,
                        setup_metadata={'con_id':123, 'observed_price':4.01})
    value.entry_price = 4.02
    value.quantity = 1
    return value


def bridge(engine, kind):
    if kind == 'healthy':
        engine.set_trade_lifecycle_engine(SimpleNamespace(
            compute_lifecycle_risk_signals=lambda: SimpleNamespace(
                max_drawdown_breached=False, drift_detected=False, too_many_open_positions=False),
            build_portfolio_state=lambda: None, get_drift_report=lambda: ()))
    elif kind == 'failing':
        def fail():
            raise ConnectionError('lifecycle telemetry unavailable')
        engine.set_trade_lifecycle_engine(SimpleNamespace(compute_lifecycle_risk_signals=fail))


@pytest.mark.parametrize('kind', ['absent', 'healthy', 'failing'])
@pytest.mark.parametrize('active', [False, True])
def test_global_kill_switch_independent_of_lifecycle(engine, kind, active):
    bridge(engine,kind)
    if active:
        engine.kill_switch.activate('regression')
    result = engine.assess_simulated_trade_intent(
        intent(), assessed_at=datetime(2026,12,23,15,1,tzinfo=timezone.utc),
        exposure=SimulationRiskExposure(occupied_slots=0, committed_notional=Decimal(0)))
    if active:
        assert not result.qualified
        assert result.max_simulated_quantity == 0
        assert 'LIFECYCLE_KILL_SWITCH_ACTIVE' in result.reason_codes
    else:
        assert result.qualified, result.reason_codes
        assert result.max_simulated_quantity >= 1
