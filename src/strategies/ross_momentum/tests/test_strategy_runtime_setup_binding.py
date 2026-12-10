from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.config.runtime_config import RunMode
from src.domain import quote_freshness
from src.domain.market_snapshot import MarketSnapshot
from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.patterns import pattern_trace
from src.strategies.ross_momentum_strategy_v1 import RossMomentumStrategyV1


class _EmptyRegistry:
    inactive_pattern_ids: set[str] = set()

    def __init__(self):
        self.calls = []

    @property
    def pattern_ids(self) -> list[str]:
        return []

    def run(self, inputs, *, trace_context=None, trace_collector=None):
        self.calls.append(inputs.symbol)
        return []


def test_runtime_setup_binding_emits_terminal_for_non_detected(monkeypatch, capsys, tmp_path):
    observed_at = datetime(2026, 9, 16, 12, 30, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return observed_at.astimezone(tz) if tz is not None else observed_at.replace(tzinfo=None)

    def bars(*, timeframe, **kwargs):
        step = {"10s": 10, "1m": 60, "5m": 300}[timeframe]
        count = 20
        # Sample the same declining tape at each cadence, with completed bars only.
        candles = []
        for index in range(count):
            seconds_since_start = (count - index) * step
            open_price = 11.0 + seconds_since_start * 0.001
            close_price = 11.0 + (seconds_since_start - step) * 0.001
            candles.append(Candle(
                open=open_price,
                high=open_price + 0.02,
                low=close_price - 0.02,
                close=close_price,
                volume=200 * step,
                timestamp=observed_at - timedelta(seconds=seconds_since_start),
            ))
        return candles

    monkeypatch.setattr(quote_freshness, "datetime", Clock)
    monkeypatch.setattr(pattern_trace, "datetime", Clock)
    monkeypatch.setattr(pattern_trace, "get_intraday_bars", bars)
    monkeypatch.setattr(pattern_trace.historical_data_provider, "get_intraday_bars", bars)
    strategy = RossMomentumStrategyV1()
    registry = _EmptyRegistry()
    strategy._pattern_registry = registry
    strategy._failure_trace_collector = pattern_trace.RossPatternFailureTraceCollector(
        evidence_root=tmp_path,
    )

    intents = strategy.process_watchlist(
        watchlist=[{
            "symbol": "BIND",
            "promotion_reason": "watchlist",
            "session_label": "PRE",
            "quote_evidence": quote_freshness.quote_evidence(observed_at, "LAST_TRADE"),
            "last_price": 11.0,
            "bid": 10.99,
            "ask": 11.01,
            "volume": 200000,
            "rvol": 6.0,
            "float_millions": 12.0,
            "premarket_high": 11.05,
            "prior_close": 10.0,
            "pct_change": 10.0,
        }],
        snapshots={"BIND": MarketSnapshot(
            symbol="BIND", bid=10.99, ask=11.01, last=11.0, volume=200000,
            asof_utc=observed_at, market_timestamp_utc=observed_at, timestamp_source="LAST_TRADE",
        )},
        session_label="PRE",
        timestamp_utc=observed_at.isoformat(),
        mode=RunMode.PAPER,
        session_phase="PRE",
    )

    out = capsys.readouterr().out
    assert intents == []
    assert registry.calls == ["BIND"]
    assert "[ROSS][TERMINAL] symbol=BIND category=SETUP_NOT_FOUND" in out
    assert strategy.last_symbol_terminal_outcomes["BIND"]["pattern_inputs_ready"] is True
