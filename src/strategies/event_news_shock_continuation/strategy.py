"""Event News Shock Continuation strategy adapter."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from math import isfinite
from statistics import mean
from types import SimpleNamespace
from typing import List

from src.config.runtime_config import RunMode
from src.core.engines.level_engine import LevelEngine
from src.core.engines.trigger_engine import TriggerEngine
from src.market_data.candidate_identity import CandidateIdentity
from src.models.data_models import PatternResult, TradeIntent
from src.news.news_intelligence_contract import NewsEvidence
from src.setup_engine.setup_families.pullbacks import RangeBreakoutPattern
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.intraday_replay import (
    SIM_RECTANGLE_MEASUREMENT, IntradayReplayCandidate, aware_time, confirmed_rectangle_break,
    contiguous_regular_bars, fresh_trigger_bar_end, long_replay_exit_reason, opening_replay_window,
    positive_number, validate_replay_evidence,
)
from src.strategies.common.synthetic_watchlist import synthetic_watchlist_symbol
from src.strategies.event_news_shock_continuation.strategy_policy_v2 import POLICY_V2


_MIN_SCORE = 0.7
_MIN_CHANGE_PCT = Decimal("3.0")
_MIN_RVOL = 1.8


@dataclass(frozen=True)
class NewsShockReplayCandidate(IntradayReplayCandidate):
    """Bind retained point-in-time news and its score to the measured equity."""

    news: NewsEvidence
    news_identity: CandidateIdentity
    score_assessed_at: datetime


@dataclass(frozen=True)
class NewsVwapReclaimReplayCandidate(NewsShockReplayCandidate):
    """Verified-news advance, VWAP loss, reclaim and subsequent continuation."""


class EventNewsShockContinuationStrategy(BaseStrategy):
    name = "EventNewsShockContinuationStrategy"
    trader_type = "EVENT"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_entries: set[int] = set()
        self._rectangle_pattern = RangeBreakoutPattern(measurement_policy=SIM_RECTANGLE_MEASUREMENT)

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []

    @staticmethod
    def _candidate(entry: object) -> object:
        if isinstance(entry, dict):
            return SimpleNamespace(
                news_score=entry.get("news_score"),
                pct_change=entry.get("pct_change"),
                relative_volume=entry.get("relative_volume"),
                rvol=entry.get("rvol"),
            )
        return entry

    def process_watchlist(self, *, watchlist: List[object], snapshots: dict, session_label: str, timestamp_utc: str, mode: RunMode, session_phase: str) -> List[TradeIntent]:
        if mode != RunMode.SIM:
            print("[EVENT][BLOCK] reason=NEWS_EVENT_UNVERIFIED")
            return []

        if any(isinstance(entry, IntradayReplayCandidate) for entry in watchlist):
            return self._evaluate_replay(watchlist, snapshots, session_label, timestamp_utc)

        intents: List[TradeIntent] = []
        for entry in watchlist:
            symbol = synthetic_watchlist_symbol(entry)
            if not symbol:
                continue
            candidate = self._candidate(entry)
            relative_volume = getattr(candidate, "relative_volume", None)
            if relative_volume is None:
                relative_volume = getattr(candidate, "rvol", None)
            measurements = (
                getattr(candidate, "news_score", None),
                getattr(candidate, "pct_change", None),
                relative_volume,
            )
            if any(isinstance(value, bool) for value in measurements):
                continue
            try:
                news_score, pct_change, rvol = map(float, measurements)
            except (TypeError, ValueError, OverflowError):
                continue
            if not all(map(isfinite, (news_score, pct_change, rvol))):
                continue
            if news_score >= _MIN_SCORE and pct_change >= float(_MIN_CHANGE_PCT) and rvol >= _MIN_RVOL:
                intents.append(
                    TradeIntent(
                        symbol=symbol,
                        direction="LONG",
                        strategy_name=self.name,
                        confidence=0.76,
                        rationale="Synthetic fixture: News shock continuation confirmed by price and relative volume.",
                        trader_type=self.trader_type,
                        synthetic=True,
                    )
                )
                break

        return intents

    def _evaluate_replay(self, watchlist, snapshots, session_label, timestamp_utc):
        assessed_at = aware_time(timestamp_utc)
        window = opening_replay_window(assessed_at, session_label)
        if window is None or (self._replay_session is not None and window.target_session < self._replay_session):
            return []
        if window.target_session != self._replay_session:
            self._replay_session = window.target_session
            self._replay_entries.clear()
        intents = []
        for replay in watchlist:
            if isinstance(replay, NewsShockReplayCandidate):
                intent = self._replay_entry(replay, snapshots.get(replay.symbol), assessed_at, window)
                if intent is not None:
                    intents.append(intent)
        return intents

    def _replay_entry(self, replay, quote, assessed_at, window):
        evidence = validate_replay_evidence(
            replay, quote, assessed_at=assessed_at,
            spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct,
        )
        row, news = replay.candidate, replay.news
        if (evidence is None or row.con_id in self._replay_entries or row.rvol < _MIN_RVOL
                or not positive_number(row.prev_close) or not isinstance(replay.news_identity, CandidateIdentity)
                or type(replay.news_identity.con_id) is not int or replay.news_identity != replay.history.contract_identity
                or not isinstance(news, NewsEvidence) or news.symbol != row.symbol
                or not all(isinstance(value, str) and value.strip()
                           for value in (news.evidence_id, news.observed_source, news.event_class))
                or news.verified_source is not True or news.is_qualifying_event_class is not True
                or news.is_generic is not False or news.dilution_or_offering is not False or news.stale is not False
                or news.retrieval_status not in ("available", "cache_hit") or news.failures
                or news.timed_out is not False or news.budget_exhausted is not False
                or not positive_number(news.heat_score)
                or not _MIN_SCORE * 100 <= news.heat_score <= 100):
            return None

        bars = contiguous_regular_bars(replay.history, window.current_open)
        vwap_reclaim = isinstance(replay, NewsVwapReclaimReplayCandidate)
        required_bars = 4 if vwap_reclaim else SIM_RECTANGLE_MEASUREMENT.formation_bars + 1
        if len(bars) < required_bars:
            return None
        current = bars[-1]
        trigger_end = fresh_trigger_bar_end(current, evidence, assessed_at)
        published = aware_time(news.published_at)
        first_seen = aware_time(news.first_seen_at)
        fetched = aware_time(news.fetched_at)
        scored = aware_time(replay.score_assessed_at)
        if (trigger_end is None or current.close <= current.open
                or None in (published, first_seen, fetched, scored)
                or not published <= first_seen <= fetched <= scored <= current.timestamp):
            return None
        event_expiry = published + timedelta(minutes=POLICY_V2.selection_plan.recency_window_minutes)
        deadline = min(window.opening_end, event_expiry)
        if assessed_at >= deadline:
            return None
        previous_close = Decimal(str(float(row.prev_close)))
        last_trade = Decimal(str(float(quote.last)))
        if (last_trade - previous_close) / previous_close * 100 < _MIN_CHANGE_PCT:
            return None

        if vwap_reclaim:
            if scored > bars[-4].timestamp:
                return None
            structure = self._confirmed_vwap_reclaim(row.symbol, bars, assessed_at)
            if structure is None:
                return None
            anchor, stop, vwap, advance_vwap = structure
            name, trigger_id = "News spike VWAP reclaim", "XL_VWAP_RECLAIM"
            structure_metadata = {"advance_vwap": advance_vwap, "vwap": vwap,
                                  "reclaim_high": anchor, "sweep_low": stop,
                                  "vwap_reclaimed_at_utc": current.timestamp.isoformat()}
        else:
            rectangle = confirmed_rectangle_break(
                self._rectangle_pattern, bars=bars, symbol=row.symbol,
                spread=quote.ask - quote.bid, assessed_at=assessed_at,
            )
            if rectangle is None:
                return None
            anchor, stop = rectangle.trigger_level, rectangle.stop_level
            name, trigger_id = "News spike rectangle break", "XL_RANGE_BREAK"
            structure_metadata = {"range_high": anchor, "range_low": stop}
        if not stop < anchor < quote.bid or current.low <= stop:
            return None
        target = quote.ask + replay.target_r * (quote.ask - stop)
        if not isfinite(target) or target <= quote.ask:
            return None
        self._replay_entries.add(row.con_id)
        trigger_at = trigger_end.isoformat()
        structure_name = "VWAP reclaim" if vwap_reclaim else "rectangle break"
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=0.76,
            rationale=f"Measured SIM news-driven {structure_name} with replay target and holding time.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name=name,
            setup_family_id="SF_NEWS_SPIKE", trigger_id=trigger_id,
            decision_id=f"P12:{row.con_id}:{trigger_at}", stop_loss_price=stop,
            take_profit_price=target, invalidation_level=stop,
            setup_metadata={
                "con_id": row.con_id, "opening_cutoff_utc": deadline.isoformat(),
                **structure_metadata, "trigger_completed_at_utc": trigger_at,
                "news_evidence_id": news.evidence_id, "news_source": news.observed_source,
                "news_class": news.event_class, "published_at_utc": published.isoformat(),
                "news_fetched_at_utc": fetched.isoformat(), "news_scored_at_utc": scored.isoformat(),
                "replay_heat_score": news.heat_score, "replay_target_r": replay.target_r,
                "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds(),
            },
        )
        intent.entry_price = quote.ask
        return intent

    @staticmethod
    def _confirmed_vwap_reclaim(symbol: str, bars: list[Candle],
                               assessed_at: datetime) -> tuple[float, float, float, float] | None:
        advance, sweep, reclaim, current = bars[-4:]
        if any(bar.volume <= 0 for bar in bars[:-1]) or current.volume <= mean(bar.volume for bar in bars[:-1]):
            return None
        level_engine = LevelEngine()
        advance_vwap = level_engine.compute_levels(symbol, bars[:-3], {"session": "RTH"}, {})["vwap"]
        if not positive_number(advance_vwap) or advance.close <= advance_vwap:
            return None
        # Freeze the reclaim level after the sweep, before the reclaim bar.
        levels = level_engine.compute_levels(symbol, bars[:-2], {"session": "RTH"}, {})
        vwap = levels["vwap"]
        if (not positive_number(vwap) or reclaim.close <= reclaim.open
                or current.low < vwap or current.close <= reclaim.high):
            return None
        setup = {
            "setup_family_id": "SF_VWAP_RECLAIM",
            "trigger_level": vwap,
            "stop_level": sweep.low,
            "invalidation_level": sweep.low,
            "source": "canonical_pattern_result",
            "execution_stream": {"observed_at_utc": assessed_at.isoformat(),
                                 "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT"},
        }
        trigger, = TriggerEngine().evaluate_triggers(
            symbol=symbol, candles=bars[:-1], levels=levels, structure={}, setups=[setup],
        )
        if not trigger["trigger_ready_now"] or trigger["trigger_type"] != "XL_VWAP_RECLAIM":
            return None
        return reclaim.high, sweep.low, vwap, advance_vwap

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        if intent.strategy_name != self.name or intent.setup_family_id != "SF_NEWS_SPIKE":
            return None
        if intent.trigger_id == "XL_VWAP_RECLAIM":
            failure_key, stop_reason, failure_reason = "vwap", "REPLAY_NEWS_SWEEP_LOW_STOP", "REPLAY_NEWS_VWAP_LOSS"
        elif intent.trigger_id == "XL_RANGE_BREAK":
            failure_key, stop_reason, failure_reason = "range_high", "REPLAY_RANGE_LOW_STOP", "REPLAY_NEWS_RANGE_FAILURE"
        else:
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get(failure_key),
            stop_reason=stop_reason, failure_reason=failure_reason,
        )
