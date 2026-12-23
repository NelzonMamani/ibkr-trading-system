from __future__ import annotations

from quote_fixtures import current_broker_quote

from catalyst_fixtures import canonical_catalyst_fixture

from types import SimpleNamespace

from src.config.config_resolver import set_config_overrides
from src.core.orchestrator import CoreOrchestrator
from src.models.data_models import TradeIntent


def _candidate(symbol: str, score: float) -> SimpleNamespace:
    return SimpleNamespace(quote_evidence=current_broker_quote(),
        symbol=symbol,
        catalyst_evidence=canonical_catalyst_fixture(symbol),
        last_price=10.0 + score,
        gap_pct=score,
        pct_change=score,
        rvol=2.5,
        volume=1_500_000,
        dollar_volume=15_000_000.0,
        rank_score=score,
        session_label="PRE",
        float_shares=12_000_000,
    )


def test_live_pipeline_bridge_logs_watchlist_focus_strategy_and_summary(monkeypatch, capsys):
    set_config_overrides(
        {
            "RUN_MODE": "READ_ONLY",
            "EXECUTION_ENABLED": False,
            "ROSS_MOMENTUM_STRATEGY_ENABLED": True,
            "SELECTED_STRATEGY": "ross_momentum",
            "SESSION_PHASE_OVERRIDE": "PREMARKET",
            "TOPN_REFRESH_SECONDS": 0,
            "WATCHLIST_REFRESH_SECONDS": 0,
            "FOCUS_REFRESH_SECONDS": 0,
            "TOPN_MAX_SYMBOLS_PER_STRATEGY": 15,
            "WATCHLIST_MAX_SYMBOLS_PER_STRATEGY": 15,
            "FOCUS_MAX_SYMBOLS_PER_STRATEGY": 5,
        }
    )

    def _scanner_cycle(**kwargs):
        # These represent newly acquired scanner observations, not pre-startup
        # quotes whose eligibility depends on constructor speed.
        watchlist = [_candidate("AAPL", 10.0), _candidate("MSFT", 9.0)]
        focus = [_candidate("AAPL", 10.0)]
        return {
            "candidate_metrics": watchlist,
            "watchlist_k": watchlist,
            "watchlist_k_symbols": [row.symbol for row in watchlist],
            "focus_m": focus,
            "focus_m_symbols": [row.symbol for row in focus],
            "candidates": focus,
            "universe_top_n": [{"symbol": row.symbol} for row in watchlist],
        }

    monkeypatch.setattr("src.core.orchestrator.run_scanner_cycle", _scanner_cycle)

    orchestrator = CoreOrchestrator()
    orchestrator._refresh_manual_focus_if_due = lambda *_args, **_kwargs: []
    orchestrator._resolve_manual_focus_candidates = lambda **kwargs: ([], [])
    orchestrator.market_data_snapshot_manager = SimpleNamespace(batch_snapshots=lambda symbols: ({}, []))
    orchestrator.strategy_runner.receive_watchlist_snapshot = lambda **kwargs: None
    orchestrator.strategy_runner.process = lambda **kwargs: [
        TradeIntent(
            symbol="AAPL",
            direction="LONG",
            strategy_name="ross_momentum",
            confidence=0.9,
            rationale="bridge test",
            pattern_name="ROSS_TEST_SETUP",
        )
    ]

    try:
        assert orchestrator.run_once() is True
    finally:
        set_config_overrides({})

    output = capsys.readouterr().out
    assert "[WATCHLIST] size=2 symbols=['AAPL', 'MSFT']" in output
    assert "[FOCUS] size=1 symbols=['AAPL']" in output, "\n".join(
        line for line in output.splitlines() if "[ROSS][QUOTE]" in line or "[ROSS][CATALYST]" in line)
    assert "[STRATEGY] runner=ross_momentum symbol=AAPL stage=evaluate" in output
    assert "[INTENT] symbol=AAPL side=LONG" in output
    assert "[DECISION] symbol=AAPL verdict=emit_intent setup=ROSS_TEST_SETUP executable=false" in output
    assert "[PIPELINE] scanner_kept=2 watchlist=2 focus=1 evaluated=1 intents=1" in output


def test_bridge_fixture_supplies_current_quote_after_slow_runtime_setup(monkeypatch, capsys):
    """Advance startup deterministically; never sleep or relax production freshness."""
    from datetime import datetime, timedelta, timezone
    from src.domain import quote_freshness
    from src.config.config_resolver import get_config
    class Clock(datetime):
        value = datetime.now(timezone.utc)
        @classmethod
        def now(cls, tz=None):
            return cls.value
    monkeypatch.setattr(quote_freshness, 'datetime', Clock)
    original = CoreOrchestrator.__init__
    def delayed_setup(self, *args, **kwargs):
        original(self, *args, **kwargs)
        Clock.value += timedelta(seconds=int(get_config('IBKR_SNAPSHOT_MAX_AGE_SECONDS')) + 1)
    monkeypatch.setattr(CoreOrchestrator, '__init__', delayed_setup)
    # The full suite may have imported a config function before another test
    # refreshed the module.  Pin the current canonical module as READ_ONLY so a
    # stale test reference can never expose the fixture to LIVE defaults.
    from src.config import config_resolver as current_config
    current_config.set_config_overrides(
        {
            "RUN_MODE": "READ_ONLY",
            "EXECUTION_ENABLED": False,
            "ROSS_MOMENTUM_STRATEGY_ENABLED": True,
            "SELECTED_STRATEGY": "ross_momentum",
            "SESSION_PHASE_OVERRIDE": "PREMARKET",
            "TOPN_REFRESH_SECONDS": 0,
            "WATCHLIST_REFRESH_SECONDS": 0,
            "FOCUS_REFRESH_SECONDS": 0,
            "TOPN_MAX_SYMBOLS_PER_STRATEGY": 15,
            "WATCHLIST_MAX_SYMBOLS_PER_STRATEGY": 15,
            "FOCUS_MAX_SYMBOLS_PER_STRATEGY": 5,
        }
    )
    captured = []
    class Capture:
        def readouterr(self):
            output = capsys.readouterr()
            captured.append(output.out)
            return output
    try:
        test_live_pipeline_bridge_logs_watchlist_focus_strategy_and_summary(monkeypatch, Capture())
    finally:
        current_config.set_config_overrides({})
    assert not any('reason=MD_STALE' in text for text in captured)
