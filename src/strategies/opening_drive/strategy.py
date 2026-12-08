"""Opening Drive scaffold and measured offline replay."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from numbers import Real
from types import SimpleNamespace
from typing import List

from src.config.runtime_config import RunMode
from src.core.engines.trigger_engine import TriggerEngine
from src.domain.market_snapshot import MarketSnapshot
from src.domain.quote_freshness import evidence_rejection, quote_evidence
from src.ibkr.market_data_client import HistoricalDataResult
from src.market_data.session_pct_change import covered_opening_window, normalize_session_label
from src.models.data_models import PatternResult, TradeIntent
from src.scanner.result_models import CandidateMetrics
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.patterns.pattern_orb import completed_opening_range_candles
from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection
from src.strategies.opening_drive.strategy_policy_v2 import POLICY_V2


@dataclass(frozen=True)
class OpeningDriveReplayCandidate:
    """An explicit SIM input using a retained, end-confirmed history receipt."""

    candidate: CandidateMetrics
    history: HistoricalDataResult
    target_r: float
    maximum_hold: timedelta

    @property
    def symbol(self) -> str:
        return self.candidate.symbol


def _aware(value: datetime | str | None) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    except ValueError:
        return None
    return parsed if isinstance(parsed, datetime) and parsed.utcoffset() is not None else None


def _positive(value: object) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool) and isfinite(value) and value > 0


class OpeningDriveStrategy(BaseStrategy):
    name = "OpeningDriveStrategy"
    trader_type = "OPENING_DRIVE"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_ranges: dict[int, list[Candle]] = {}
        self._replay_entries: set[int] = set()

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []

    @staticmethod
    def _candidate(entry: object) -> object:
        if isinstance(entry, dict):
            return SimpleNamespace(symbol=entry.get("symbol"))
        return entry

    @staticmethod
    def _score(seed: str, *, scale: int = 10_000) -> float:
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
        return (int(digest[:8], 16) % scale) / scale

    def _first_symbol(self, watchlist: List[object]) -> str | None:
        for entry in watchlist:
            symbol = getattr(self._candidate(entry), "symbol", None)
            if symbol:
                return str(symbol)
        return None

    def process_watchlist(self, *, watchlist: List[object], snapshots: dict, session_label: str, timestamp_utc: str, mode: RunMode, session_phase: str) -> List[TradeIntent]:
        if mode != RunMode.SIM:
            return []
        replay_candidates = [entry for entry in watchlist if isinstance(entry, OpeningDriveReplayCandidate)]
        if replay_candidates:
            return self._evaluate_replay(replay_candidates, snapshots, session_label, timestamp_utc)

        # Ordinary SIM callers retain the explicitly synthetic timestamp scaffold.
        symbol = self._first_symbol(watchlist)
        if not symbol:
            return []
        if not self._qualifies(timestamp_utc=timestamp_utc, session_phase=session_phase):
            return []
        confidence = 0.55 + self._score(f"{self.name}:{symbol}:{timestamp_utc}", scale=1000) * 0.2
        return [
            TradeIntent(
                symbol=symbol,
                direction="LONG",
                strategy_name=self.name,
                confidence=round(confidence, 4),
                rationale="Synthetic Opening Drive simulation using a deterministic timestamp bucket.",
                trader_type=self.trader_type,
                synthetic=True,
            )
        ]

    def _evaluate_replay(self, candidates, snapshots, session_label, timestamp_utc):
        assessed_at = _aware(timestamp_utc)
        if assessed_at is None or normalize_session_label(session_label) not in {"RTH", "RTH_OPEN"}:
            return []
        window = covered_opening_window(assessed_at)
        if window is None or window.phase != "RTH_OPEN":
            return []
        if self._replay_session is not None and window.target_session < self._replay_session:
            return []
        if self._replay_session != window.target_session:
            self._replay_session = window.target_session
            self._replay_ranges.clear()
            self._replay_entries.clear()
        intents = []
        for replay in candidates:
            intent = self._replay_entry(replay, snapshots.get(replay.symbol), assessed_at, window)
            if intent is not None:
                intents.append(intent)
        return intents

    def _replay_entry(self, replay, snapshot, assessed_at, window):
        row, history = replay.candidate, replay.history
        con_id = row.con_id
        if (type(con_id) is not int or con_id <= 0 or con_id in self._replay_entries
                or row.data_quality_ok is not True or row.data_quality_flags or row.data_integrity_flags
                or row.halted is not False or row.ssr is not False or not _positive(row.reference_price)
                or not _positive(row.rvol) or not _positive(replay.target_r)
                or not isinstance(replay.maximum_hold, timedelta) or replay.maximum_hold <= timedelta(0)):
            return None
        if not self._replay_quote_valid(snapshot, row.symbol, con_id, assessed_at):
            return None

        if (not isinstance(history, HistoricalDataResult) or history.status != "COMPLETE_BARS"
                or type(history.request_id) is not int or history.request_id <= 0):
            return None
        identity, request = history.contract_identity, history.request_spec
        dispatched = _aware(history.request_dispatched_at_utc)
        completed = _aware(history.completed_at_utc)
        if (identity != history.dispatched_contract_identity or identity is None
                or type(identity.con_id) is not int
                or (identity.symbol, identity.con_id, identity.sec_type, identity.currency) != (row.symbol, con_id, "STK", "USD")
                or request is None or request.bar_size_setting != "1 min" or request.what_to_show != "TRADES"
                or request.format_date != 2 or request.timestamp_semantics != "UTC_BAR_START"
                or request.keep_up_to_date is not False or dispatched is None or completed is None
                or not dispatched <= completed <= assessed_at or not all(isinstance(bar, Candle) for bar in history)
                or abcd_candle_rejection(history, observed_at_utc=completed, require_clock=True)):
            return None

        opening = completed_opening_range_candles(history, completed)
        if not opening:
            return None
        frozen = self._replay_ranges.setdefault(con_id, opening)
        if opening != frozen:
            return None
        minute = timedelta(minutes=1)
        range_end = frozen[-1].timestamp + minute
        subsequent = [bar for bar in history if bar.timestamp >= range_end]
        if not subsequent or any(bar.timestamp != range_end + index * minute for index, bar in enumerate(subsequent)):
            return None
        last = subsequent[-1]
        bar_end = last.timestamp + minute
        if bar_end > completed or bar_end > _aware(snapshot.asof_utc):
            return None
        orh = max(bar.high for bar in frozen)
        orl = min(bar.low for bar in frozen)
        if (snapshot.bid <= orh or any(bar.low <= orl for bar in subsequent)
                or any(bar.close > orh for bar in subsequent[:-1])
                or last.volume <= sum(bar.volume for bar in frozen) / len(frozen)):
            return None
        setup = {
            "setup_family_id": "OPENING_RANGE_BREAKOUT", "trigger_level": orh,
            "stop_level": orl, "invalidation_level": orl, "source": "canonical_pattern_result",
            "execution_stream": {"observed_at_utc": assessed_at.isoformat(),
                                 "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT"},
        }
        trigger, = TriggerEngine().evaluate_triggers(
            symbol=row.symbol, candles=list(history), levels={}, structure={}, setups=[setup])
        if not trigger["trigger_ready_now"] or trigger["trigger_type"] != "XL_ORB_BREAK":
            return None

        target = snapshot.ask + replay.target_r * (snapshot.ask - orl)
        if not isfinite(target) or target <= snapshot.ask:
            return None
        self._replay_entries.add(con_id)
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=0.70,
            rationale="Measured SIM opening-range break. Target and holding time are replay hypotheses.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name="Opening Range Breakout",
            setup_family_id=setup["setup_family_id"], trigger_id=trigger["trigger_type"],
            decision_id=f"P05:{con_id}:{bar_end.isoformat()}", stop_loss_price=orl,
            take_profit_price=target, invalidation_level=orl,
            setup_metadata={"range_high": orh, "range_low": orl, "con_id": con_id,
                            "range_started_at_utc": frozen[0].timestamp.isoformat(),
                            "range_completed_at_utc": range_end.isoformat(),
                            "trigger_completed_at_utc": bar_end.isoformat(),
                            "opening_cutoff_utc": window.opening_end.isoformat(),
                            "replay_target_r": replay.target_r,
                            "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds()},
        )
        intent.entry_price = snapshot.ask
        return intent

    @staticmethod
    def _replay_quote_valid(snapshot, symbol, con_id, assessed_at):
        if (not isinstance(snapshot, MarketSnapshot) or snapshot.symbol != symbol
                or type(snapshot.con_id) is not int or snapshot.con_id != con_id
                or not snapshot.snapshot_complete or snapshot.market_data_type_confirmed is not True
                or snapshot.returned_market_data_type != "LIVE" or snapshot.data_quality_flags
                or not all(_positive(value) for value in (snapshot.last, snapshot.bid, snapshot.ask))
                or snapshot.ask <= snapshot.bid):
            return False
        trade_at, acquired_at = _aware(snapshot.market_timestamp_utc), _aware(snapshot.asof_utc)
        return (trade_at is not None and acquired_at is not None and trade_at <= acquired_at <= assessed_at
                and evidence_rejection(quote_evidence(trade_at, snapshot.timestamp_source), now=assessed_at) is None
                and (snapshot.ask - snapshot.bid) / snapshot.last * 100 <= POLICY_V2.liquidity_sanity_model.spread_max_pct)

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        """Choose an offline exit from a completed post-fill minute for this replay."""
        metadata = intent.setup_metadata or {}
        cutoff = _aware(metadata.get("opening_cutoff_utc"))
        assessed = _aware(assessed_at)
        filled = _aware(filled_at)
        started = _aware(bar.timestamp)
        if (intent.strategy_name != self.name or not intent.synthetic or intent.trigger_id != "XL_ORB_BREAK"
                or cutoff is None or assessed is None or filled is None or started is None
                or not all(_positive(value) for value in (intent.stop_loss_price, intent.take_profit_price,
                                                          metadata.get("range_high"), metadata.get("replay_maximum_hold_seconds")))
                or started < filled or started + timedelta(minutes=1) > assessed
                or abcd_candle_rejection([bar], observed_at_utc=assessed, require_clock=True)):
            return None
        if bar.low <= intent.stop_loss_price:
            return "REPLAY_RANGE_LOW_STOP"
        if bar.high >= intent.take_profit_price:
            return "REPLAY_TARGET"
        if bar.close <= metadata["range_high"]:
            return "REPLAY_RANGE_FAILURE"
        if assessed >= cutoff:
            return "REPLAY_OPENING_CUTOFF"
        if (assessed - filled).total_seconds() >= metadata["replay_maximum_hold_seconds"]:
            return "REPLAY_TIME_STOP"
        return None

    def _qualifies(self, *, timestamp_utc: str, session_phase: str) -> bool:
        normalized_phase = str(session_phase or "").upper()
        if normalized_phase not in {"OPEN", "MORNING"}:
            return False
        bucket = self._score(f"opening-drive:{timestamp_utc}", scale=100)
        return bucket >= 0.35
