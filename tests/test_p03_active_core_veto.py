"""Actual Core retains P03 policy vetoes; this is no positive admission proof."""
from datetime import datetime, timedelta, timezone

import pytest

from test_pr1082_rth_watchlist_continuity import (
    _install_runtime_harness, _row, _payload, _reset_config,
)
from test_flat_top_production_handoff import forbid_collection_and_execution, forbid_io
from src.core import orchestrator
from src.domain import quote_freshness
from src.strategy.strategy_runner import StrategyRunner


@pytest.mark.parametrize("forced_session,scan_delay,quote_offset,reason", [
    (True, 0, 0, "SESSION_OR_TIME_UNKNOWN_OR_DISALLOWED"),
    (False, 0, 0, "MACRO_EVENT_STATE_UNKNOWN"),
    (False, 2, 0, "MACRO_EVENT_STATE_UNKNOWN"),
    (False, 2, 1, "QUOTE_TIME_UNKNOWN_OR_INVALID"),
    (False, 2, -16, "QUOTE_TIME_UNKNOWN_OR_INVALID"),
], ids=["forced-session", "actual-opening-without-regime-source",
        "fresh-after-cycle-start", "future-at-decision", "stale-at-decision"])
def test_actual_core_preserves_p03_all_veto_without_fallback(
    monkeypatch, capsys, forced_session, scan_delay, quote_offset, reason,
):
    assessment = datetime(2026, 11, 13, 14, 50, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return assessment.astimezone(tz) if tz is not None else assessment.replace(tzinfo=None)

    monkeypatch.setattr(orchestrator, "datetime", Clock)
    monkeypatch.setattr(quote_freshness, "datetime", Clock)
    row = _row("TEST", quote_factory=lambda: quote_freshness.quote_evidence(
        assessment + timedelta(seconds=quote_offset), "LAST_TRADE",
    ))
    # Measurements alone do not establish the required regime/entry contract.
    row.session = "RTH_OPEN"
    row.last_price = 100.
    row.bid, row.ask, row.spread = 99.99, 100.01, .02
    row.atr, row.vwap, row.ema9, row.ema20 = 1., 102., 102., 102.
    row.failed_breakout_down_flag = True
    def acquire():
        nonlocal assessment
        assessment += timedelta(seconds=scan_delay)
        return _payload([row], focus=[row])

    core, scanner_calls, _ = _install_runtime_harness(
        monkeypatch, [acquire], run_mode="SIM",
        config_overrides={
            "SELECTED_STRATEGY": "mean_reversion",
            "ROSS_MOMENTUM_STRATEGY_ENABLED": False,
            "MEAN_REVERSION_STRATEGY_ENABLED": True,
            "SCANNER_DATA_SOURCE": "IBKR",
            "LIVE_EXECUTION_PROBE_MODE": False,
            "IBKR_SNAPSHOT_MAX_AGE_SECONDS": 15,
            "FORCE_EXECUTION_ON_TRADE_READY": False,
            "FORCE_RISK_APPROVAL_FOR_TRADE_READY": False,
        },
    )
    if not forced_session:
        monkeypatch.delenv("FORCE_SESSION")
    core.strategy_runner.process = StrategyRunner.process.__get__(core.strategy_runner)
    received = []
    real_integrity = core._enforce_ross_execution_integrity

    def observed_integrity(intents):
        proposed = list(intents)
        result = real_integrity(proposed)
        received.append((proposed, list(result)))
        return result

    monkeypatch.setattr(core, "_enforce_ross_execution_integrity", observed_integrity)
    assert core.run_once()
    out = capsys.readouterr().out
    assert len(scanner_calls) == len(received) == 1
    assert received == [([], [])]
    assert f"[MEAN_REVERSION][EVAL] symbol=TEST decision=SKIP reason={reason}" in out
    assert "[MEAN_REVERSION][FALLBACK]" not in out
    assert "[MEAN_REVERSION][SIGNAL]" not in out
    assert core.trade_registry.count_active() == 0
    assert core.execution_engine._native_orders == {}
