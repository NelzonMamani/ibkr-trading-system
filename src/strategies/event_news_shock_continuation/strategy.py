"""Event News Shock Continuation strategy adapter."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from math import isfinite
from statistics import mean
from types import SimpleNamespace
from typing import List
import json

from src.config.runtime_config import RunMode
from src.core.engines.level_engine import LevelEngine
from src.core.engines.trigger_engine import TriggerEngine
from src.ibkr.market_data_client import HistoricalDataResult
from src.market_data.candidate_identity import CandidateIdentity
from src.models.data_models import PatternResult, TradeIntent
from src.news.news_intelligence_contract import NewsEvidence
from src.setup_engine.setup_families.pullbacks import RangeBreakoutPattern
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.candles.functional import average_range, range_expansion
from src.strategies.common.intraday_replay import (
    replay_fill_follows_entry,
    SIM_RECTANGLE_MEASUREMENT, IntradayReplayCandidate, aware_time, confirmed_rectangle_break,
    contiguous_regular_bars, fresh_trigger_bar_end, long_replay_exit_reason, opening_replay_window,
    positive_number, validate_replay_evidence,
)
from src.strategies.common.synthetic_watchlist import synthetic_watchlist_symbol
from src.strategies.event_news_shock_continuation.research_patterns import measure_pattern
from src.strategies.event_news_shock_continuation.research_context import SecondaryNewsFact, context_break
from src.strategies.event_news_shock_continuation.premarket_break import measure_premarket_break
from src.strategies.event_news_shock_continuation.strategy_policy_v2 import POLICY_V2


_MIN_SCORE = 0.7
_MIN_CHANGE_PCT = Decimal("3.0")
_MIN_RVOL = 1.8


@dataclass(frozen=True)
class NewsReplayRevision:
    """SIM notice against a previously published story, from the same observed source."""

    identity: CandidateIdentity
    evidence_id: str
    observed_source: str
    action: str
    published_at: datetime
    observed_at: datetime


@dataclass(frozen=True)
class NewsShockReplayCandidate(IntradayReplayCandidate):
    """Bind retained point-in-time news and its score to the measured equity."""

    news: NewsEvidence
    news_identity: CandidateIdentity
    score_assessed_at: datetime
    revisions: tuple[NewsReplayRevision, ...] = field(default=(), kw_only=True)


@dataclass(frozen=True)
class NewsContextReplayCandidate(NewsShockReplayCandidate):
    """Research S06/S08/S09/S10 mapped to the common post-news breakout owner."""
    setup_code: str
    secondary: SecondaryNewsFact | None = None
    secondary_revisions: tuple[NewsReplayRevision, ...] = ()

    @property
    def research_setup_id(self):
        return self.setup_code


@dataclass(frozen=True)
class NewsPremarketHighReplayCandidate(NewsShockReplayCandidate):
    premarket_history: HistoricalDataResult
    prior_close_history: HistoricalDataResult
    research_setup_id = "P12-S09"


@dataclass(frozen=True)
class NewsVwapReclaimReplayCandidate(NewsShockReplayCandidate):
    """Verified-news advance, VWAP loss, reclaim and subsequent continuation."""
    research_setup_id = "P12-S07"


@dataclass(frozen=True)
class NewsEventAnchoredReclaimReplayCandidate(NewsVwapReclaimReplayCandidate):
    """Anchor a replay VWAP to the first whole RTH minute after publication."""


@dataclass(frozen=True)
class NewsVwapHoldReplayCandidate(NewsShockReplayCandidate):
    """S07: accepted post-news closes above prior-bar VWAP through a tested base."""
    research_setup_id = "P12-S07"


@dataclass(frozen=True)
class NewsContinuationReplayCandidate(NewsShockReplayCandidate):
    """Advance after news, hold over the first leg midpoint and break the base."""


@dataclass(frozen=True)
class NewsRangeExpansionReplayCandidate(NewsShockReplayCandidate):
    """A wider post-news breakout candle resolves the established range."""


@dataclass(frozen=True)
class NewsHighOfDayReplayCandidate(NewsShockReplayCandidate):
    """Post-news participation breaks the frozen regular-session high."""


@dataclass(frozen=True)
class NewsPatternReplayCandidate(NewsShockReplayCandidate):
    """Replay one named post-news entry variant using the common P12 gates."""

    research_setup_id: str


@dataclass(frozen=True)
class HaltResumeReplayReceipt:
    """Retained synthetic halt and actual trade-resumption facts for one instrument."""
    identity: CandidateIdentity
    news_evidence_id: str
    source_id: str
    status: str
    halted_at: datetime
    resumed_at: datetime
    observed_at: datetime


@dataclass(frozen=True)
class NewsHaltResumeReplayCandidate(NewsShockReplayCandidate):
    halt: HaltResumeReplayReceipt


def _post_resume_trades(replay, opened_at):
    halt = replay.halt
    if (not isinstance(halt, HaltResumeReplayReceipt)
            or not isinstance(halt.identity, CandidateIdentity) or type(halt.identity.con_id) is not int
            or halt.identity != replay.news_identity or halt.news_evidence_id != replay.news.evidence_id
            or not isinstance(halt.source_id, str) or not halt.source_id.strip()
            or halt.status != "TRADING_RESUMED"):
        return []
    halted, resumed, observed = (aware_time(value) for value in (halt.halted_at, halt.resumed_at, halt.observed_at))
    scored = aware_time(replay.score_assessed_at)
    if (None in (halted, resumed, observed, scored) or not opened_at < halted < resumed <= observed
            or scored > resumed or halted.second or halted.microsecond or resumed.second or resumed.microsecond):
        return []
    # Only complete minute-aligned episodes are modeled. No trades or filled-in bars during the halt.
    minute = timedelta(minutes=1)
    session = [bar for bar in replay.history if bar.timestamp >= opened_at]
    pre = [bar for bar in session if bar.timestamp < halted]
    if (not pre or pre[-1].timestamp + minute != halted
            or any(bar.timestamp != opened_at + i * minute for i, bar in enumerate(pre))
            or any(halted <= bar.timestamp < resumed for bar in session)):
        return []
    post = contiguous_regular_bars(replay.history, resumed)
    if not post or observed > post[-1].timestamp or any(bar.volume <= 0 for bar in post):
        return []
    return post


class EventNewsShockContinuationStrategy(BaseStrategy):
    name = "EventNewsShockContinuationStrategy"
    trader_type = "EVENT"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_entries: set[int] = set()
        self._superseded_news: dict[tuple[int, str, str], datetime] = {}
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

    @staticmethod
    def _report_replay(replay, timestamp, reason, intent=None):
        metadata = intent.setup_metadata if intent is not None else {}
        record = {
            "strategy_id": "P12",
            "assessed_at": timestamp,
            "symbol": getattr(replay.candidate, "symbol", None),
            "event_id": getattr(replay.news, "evidence_id", None),
            "replay_type": type(replay).__name__,
            "research_setup_id": metadata.get("research_setup_id") or getattr(replay, "research_setup_id", None),
            "decision": "PROPOSED" if intent is not None else "REJECTED",
            "reason": reason,
            "family": intent.setup_family_id if intent is not None else None,
            "decision_id": intent.decision_id if intent is not None else None,
        }
        print("[P12][REPLAY_DECISION] " + json.dumps(record, default=str))

    def _evaluate_replay(self, watchlist, snapshots, session_label, timestamp_utc):
        assessed_at = aware_time(timestamp_utc)
        window = opening_replay_window(assessed_at, session_label)
        if window is None or (self._replay_session is not None and window.target_session < self._replay_session):
            for replay in watchlist:
                if isinstance(replay, NewsShockReplayCandidate):
                    self._report_replay(replay, timestamp_utc, "SESSION_INELIGIBLE")
            return []
        if window.target_session != self._replay_session:
            self._replay_session = window.target_session
            self._replay_entries.clear()
            self._superseded_news.clear()
        candidates = []
        for replay in watchlist:
            if not isinstance(replay, NewsShockReplayCandidate):
                continue
            keys = self._collect_news_revisions(replay, assessed_at)
            if isinstance(replay, NewsContextReplayCandidate) and replay.setup_code == "P12-S10":
                secondary = replay.secondary
                if (not isinstance(secondary, SecondaryNewsFact) or secondary.identity != replay.news_identity
                        or not isinstance(secondary.news, NewsEvidence)):
                    self._report_replay(replay, timestamp_utc, "SECONDARY_NEWS_IDENTITY_INVALID")
                    continue
                mirror = replace(replay, news=secondary.news, revisions=replay.secondary_revisions)
                secondary_keys = self._collect_news_revisions(mirror, assessed_at)
                if not secondary_keys or not keys:
                    self._report_replay(replay, timestamp_utc, "NEWS_IDENTITY_OR_REVISION_INVALID")
                    continue
                keys.extend(secondary_keys)
            if keys:
                candidates.append((replay, keys))
            else:
                self._report_replay(replay, timestamp_utc, "NEWS_IDENTITY_OR_REVISION_INVALID")
        evaluated = []
        first_proposals = {}
        conflicts = set()
        for replay, keys in candidates:
            if any(key in self._superseded_news and self._superseded_news[key] <= assessed_at for key in keys):
                result = "NEWS_SUPERSEDED"
            else:
                result = self._replay_entry(replay, snapshots.get(replay.symbol), assessed_at, window)
            proposal_key = None
            if isinstance(result, TradeIntent):
                proposal_key = (
                    replay.news_identity.con_id, replay.news.evidence_id,
                    result.setup_family_id, result.trigger_id, result.pattern_name,
                )
                first = first_proposals.setdefault(proposal_key, result)
                if result != first or result.entry_price != first.entry_price:
                    conflicts.add(proposal_key)
            evaluated.append((replay, proposal_key, result))

        # Keep first-qualified precedence across distinct setups and stories.
        intents = []
        for replay, proposal_key, result in evaluated:
            con_id = replay.news_identity.con_id
            if proposal_key in conflicts:
                result = "CONFLICTING_REPLAY_PROPOSALS"
            elif con_id in self._replay_entries and result not in ("NEWS_SUPERSEDED", "MARKET_EVIDENCE_INVALID"):
                result = "ALREADY_ENTERED_SESSION"
            if isinstance(result, TradeIntent):
                self._replay_entries.add(con_id)
                intents.append(result)
                self._report_replay(replay, timestamp_utc, "SETUP_CONFIRMED", result)
            else:
                self._report_replay(replay, timestamp_utc, result or "STRUCTURE_OR_PRICE_UNCONFIRMED")
        return intents

    def _collect_news_revisions(self, replay, assessed_at):
        news = replay.news
        identity = replay.news_identity
        if (not isinstance(news, NewsEvidence) or not isinstance(identity, CandidateIdentity)
                or identity != getattr(replay.history, "contract_identity", None)
                or news.symbol != identity.symbol or type(identity.con_id) is not int
                or getattr(replay.candidate, "con_id", None) != identity.con_id
                or news.verified_source is not True or not isinstance(replay.revisions, tuple)
                or not isinstance(news.evidence_id, str) or not news.evidence_id.strip()):
            return ()
        keys = [(identity.con_id, "story", news.evidence_id)]
        if news.duplicate_cluster_id is not None:
            if not isinstance(news.duplicate_cluster_id, str) or not news.duplicate_cluster_id.strip():
                return ()
            keys.append((identity.con_id, "cluster", news.duplicate_cluster_id))
        original_time = aware_time(news.published_at)
        # Inspect notices before choosing a family so watchlist order cannot revive a reprint.
        earliest = None
        for notice in replay.revisions:
            if (not isinstance(notice, NewsReplayRevision) or notice.identity != identity
                    or notice.evidence_id != news.evidence_id or not isinstance(notice.observed_source, str)
                    or not notice.observed_source.strip() or notice.observed_source != news.observed_source
                    or notice.action not in ("CORRECTION", "WITHDRAWAL")):
                return ()
            publication, observation = aware_time(notice.published_at), aware_time(notice.observed_at)
            if original_time is None or publication is None or observation is None or not original_time <= publication <= observation:
                return ()
            if observation <= assessed_at:
                earliest = observation if earliest is None else min(earliest, observation)
        if earliest is not None:
            for key in keys:
                self._superseded_news[key] = min(self._superseded_news.get(key, earliest), earliest)
        return keys

    @staticmethod
    def _qualified_article(news):
        return (
            all(isinstance(value, str) and value.strip()
                for value in (news.evidence_id, news.observed_source, news.event_class))
            and news.verified_source is True and news.is_qualifying_event_class is True
            and news.is_generic is False and news.dilution_or_offering is False and news.stale is False
            and news.retrieval_status in ("available", "cache_hit") and not news.failures
            and news.timed_out is False and news.budget_exhausted is False
            and positive_number(news.heat_score) and _MIN_SCORE * 100 <= news.heat_score <= 100
        )

    def _replay_entry(self, replay, quote, assessed_at, window) -> TradeIntent | str | None:
        evidence = validate_replay_evidence(
            replay, quote, assessed_at=assessed_at,
            spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct,
        )
        row, news = replay.candidate, replay.news
        if evidence is None:
            return "MARKET_EVIDENCE_INVALID"
        if row.con_id in self._replay_entries:
            return "ALREADY_ENTERED_SESSION"
        if row.rvol < _MIN_RVOL:
            return "INSUFFICIENT_RELATIVE_VOLUME"
        if (not positive_number(row.prev_close) or not isinstance(replay.news_identity, CandidateIdentity)
                or type(replay.news_identity.con_id) is not int or replay.news_identity != replay.history.contract_identity
                or not isinstance(news, NewsEvidence) or news.symbol != row.symbol
                or not self._qualified_article(news)):
            return "NEWS_OR_REFERENCE_INELIGIBLE"

        halt_resume = isinstance(replay, NewsHaltResumeReplayCandidate)
        bars = (_post_resume_trades(replay, window.current_open) if halt_resume
                else contiguous_regular_bars(replay.history, window.current_open))
        vwap_reclaim = isinstance(replay, NewsVwapReclaimReplayCandidate)
        required_bars = 4 if vwap_reclaim else SIM_RECTANGLE_MEASUREMENT.formation_bars + 1
        if isinstance(replay, NewsPatternReplayCandidate):
            required_bars = 3  # Individual pattern owners enforce their full lookbacks.
        if len(bars) < required_bars:
            return "INSUFFICIENT_ELIGIBLE_BARS"
        current = bars[-1]
        trigger_end = fresh_trigger_bar_end(current, evidence, assessed_at)
        published = aware_time(news.published_at)
        first_seen = aware_time(news.first_seen_at)
        fetched = aware_time(news.fetched_at)
        scored = aware_time(replay.score_assessed_at)
        if trigger_end is None or current.close <= current.open:
            return "TRIGGER_BAR_INELIGIBLE"
        if (None in (published, first_seen, fetched, scored)
                or not published <= first_seen <= fetched <= scored <= current.timestamp):
            return "NEWS_CHRONOLOGY_INVALID"
        event_expiry = published + timedelta(minutes=POLICY_V2.selection_plan.recency_window_minutes)
        deadline = min(window.opening_end, event_expiry)
        if assessed_at >= deadline:
            return "ENTRY_WINDOW_EXPIRED"
        previous_close = Decimal(str(float(row.prev_close)))
        last_trade = Decimal(str(float(quote.last)))
        if (last_trade - previous_close) / previous_close * 100 < _MIN_CHANGE_PCT:
            return "INSUFFICIENT_PRICE_SHOCK"

        family = "SF_NEWS_SPIKE"
        if isinstance(replay, NewsPatternReplayCandidate):
            pattern = measure_pattern(
                replay.research_setup_id, bars=bars, scored=scored, symbol=row.symbol,
                spread=quote.ask - quote.bid, assessed_at=assessed_at, rectangle=self._rectangle_pattern,
            )
            if pattern is None:
                return None
            name, anchor, stop = pattern
            family, trigger_id = "SF_EVENT_CONTINUATION", "XL_RANGE_BREAK"
            structure_metadata = {"research_setup_id": replay.research_setup_id, "range_high": anchor,
                                  "range_low": stop}
        elif vwap_reclaim:
            if scored > bars[-4].timestamp:
                return None
            event_anchored = isinstance(replay, NewsEventAnchoredReclaimReplayCandidate)
            vwap_bars = bars
            if event_anchored:
                if published < window.current_open:
                    return None
                # A mixed minute contains unknown pre-release volume.
                vwap_bars = [bar for bar in bars if bar.timestamp >= published]
                if len(vwap_bars) < 4:
                    return None
            structure = self._confirmed_vwap_reclaim(row.symbol, vwap_bars, assessed_at)
            if structure is None:
                return None
            anchor, stop, vwap, advance_vwap = structure
            name, trigger_id = "News spike VWAP reclaim", "XL_VWAP_RECLAIM"
            structure_metadata = {"research_setup_id": "P12-S07", "vwap_variant": "RECLAIM", "advance_vwap": advance_vwap, "vwap": vwap,
                                  "reclaim_high": anchor, "sweep_low": stop,
                                  "vwap_reclaimed_at_utc": current.timestamp.isoformat()}
            if event_anchored:
                name = "News event-anchored VWAP reclaim"
                structure_metadata.update(vwap_variant="EVENT_ANCHORED_RECLAIM",
                                          vwap_anchor_start_utc=vwap_bars[0].timestamp.isoformat())
        elif isinstance(replay, NewsPremarketHighReplayCandidate):
            if not all(isinstance(item, HistoricalDataResult)
                       for item in (replay.premarket_history, replay.prior_close_history)):
                return None
            measured = measure_premarket_break(replay, bars, quote, scored, window)
            if measured is None:
                return None
            anchor, stop, structure_metadata = measured
            family, trigger_id = "SF_EVENT_CONTINUATION", "XL_RANGE_BREAK"
            name = "News gap premarket-high break"
        elif isinstance(replay, NewsHighOfDayReplayCandidate):
            if scored > bars[-2].timestamp or any(bar.volume <= 0 for bar in bars[-6:]):
                return None
            levels = LevelEngine().compute_levels(row.symbol, bars[:-1], {"session": "RTH"}, {})
            anchor, stop = levels["hod"], bars[-2].low
            average_volume = mean(bar.volume for bar in bars[-6:-1])
            if not positive_number(anchor) or current.volume <= average_volume or current.close <= anchor:
                return None
            family, trigger_id = "SF_HIGH_OF_DAY_BREAK", "XL_HOD_BREAK"
            setup = {
                "setup_family_id": family, "trigger_level": anchor, "stop_level": stop,
                "invalidation_level": stop, "source": "canonical_pattern_result",
                "execution_stream": {"observed_at_utc": assessed_at.isoformat(),
                                     "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT"},
            }
            trigger, = TriggerEngine().evaluate_triggers(
                symbol=row.symbol, candles=bars, levels={**levels, "avg_volume": average_volume},
                structure={}, setups=[setup],
            )
            if not trigger["trigger_ready_now"] or trigger["trigger_type"] != trigger_id:
                return None
            name = "News high of day break"
            structure_metadata = {"prior_session_high": anchor, "previous_low": stop}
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
            formation_start = len(bars) - SIM_RECTANGLE_MEASUREMENT.formation_bars - 1
            base = bars[formation_start:-1]
            if type(replay) is NewsShockReplayCandidate and scored <= base[0].timestamp:
                structure_metadata["research_setup_id"] = "P12-S02"
            if isinstance(replay, NewsVwapHoldReplayCandidate):
                if formation_start < 1:
                    return None
                impulse = bars[formation_start - 1]
                if (scored > impulse.timestamp or impulse.close <= impulse.open
                        or impulse.close < float(previous_close * (1 + _MIN_CHANGE_PCT / 100))
                        or any(bar.volume <= 0 for bar in bars)):
                    return None
                engine = LevelEngine()
                touched = False
                # Only VWAP known before each base bar may qualify that bar.
                for i in range(formation_start, len(bars) - 1):
                    vwap = engine.compute_levels(row.symbol, bars[:i], {"session": "RTH"}, {})["vwap"]
                    if not positive_number(vwap) or bars[i].close <= vwap:
                        return None
                    touched = touched or bars[i].low <= vwap
                if not touched:
                    return None
                family, name = "SF_EVENT_CONTINUATION", "News VWAP hold and base break"
                structure_metadata.update(research_setup_id="P12-S07", vwap_variant="HOLD",
                                          vwap_hold_reference=vwap)
            elif isinstance(replay, NewsContextReplayCandidate):
                if replay.setup_code == "P12-S10":
                    second = replay.secondary
                    if not self._qualified_article(second.news):
                        return None
                    times = [aware_time(value) for value in (second.news.published_at, second.news.first_seen_at,
                             second.news.fetched_at, second.score_assessed_at)]
                    if None in times or not times[0] <= times[1] <= times[2] <= times[3] <= current.timestamp:
                        return None
                elif replay.secondary is not None or replay.secondary_revisions:
                    return None
                extra = context_break(replay.setup_code, bars, base, anchor, previous_close, scored,
                                      news, replay.secondary)
                if extra is None or quote.bid <= extra["context_failure_level"] or scored > base[0].timestamp:
                    return None
                family, name = "SF_EVENT_CONTINUATION", replay.setup_code
                structure_metadata.update(extra, research_setup_id=replay.setup_code)
            elif isinstance(replay, NewsContinuationReplayCandidate):
                if formation_start < 1:
                    return None
                impulse = bars[formation_start - 1]
                if (scored > impulse.timestamp or impulse.close <= impulse.open
                        or impulse.close < float(previous_close * (1 + _MIN_CHANGE_PCT / 100))
                        or stop <= (impulse.open + impulse.close) / 2 or current.close <= impulse.high):
                    return None
                family, name = "SF_EVENT_CONTINUATION", "News impulse and second-leg breakout"
                structure_metadata["impulse_high"] = impulse.high
            elif isinstance(replay, NewsRangeExpansionReplayCandidate):
                baseline_range = average_range(base)
                if (scored > base[0].timestamp or any(bar.volume <= 0 for bar in base)
                        or not range_expansion(current, baseline_range).detected):
                    return None
                family, name = "SF_RANGE_EXPANSION", "News range expansion"
                structure_metadata["baseline_average_range"] = baseline_range
        if halt_resume:
            family, name = "SF_HALT_RESUME", "News halt resumption range break"
            structure_metadata.update(halt_source=replay.halt.source_id,
                                      halted_at_utc=aware_time(replay.halt.halted_at).isoformat(),
                                      resumed_at_utc=aware_time(replay.halt.resumed_at).isoformat(),
                                      resume_observed_at_utc=aware_time(replay.halt.observed_at).isoformat())
        if not stop < anchor < quote.bid or current.low <= stop:
            return None
        target = quote.ask + replay.target_r * (quote.ask - stop)
        if not isfinite(target) or target <= quote.ask:
            return None
        trigger_at = trigger_end.isoformat()
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=0.76,
            rationale=f"Measured SIM {name} with replay target and holding time.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name=name,
            setup_family_id=family, trigger_id=trigger_id,
            decision_id=f"P12:{row.con_id}:{trigger_at}", stop_loss_price=stop,
            take_profit_price=target, invalidation_level=stop,
            setup_metadata={
                "con_id": row.con_id, "opening_cutoff_utc": deadline.isoformat(),
                "entry_assessed_at_utc": assessed_at.isoformat(),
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
        if not replay_fill_follows_entry(intent, filled_at):
            return None
        if intent.strategy_name != self.name:
            return None
        if (intent.setup_family_id, intent.trigger_id) == ("SF_NEWS_SPIKE", "XL_VWAP_RECLAIM"):
            failure_key, stop_reason, failure_reason = "vwap", "REPLAY_NEWS_SWEEP_LOW_STOP", "REPLAY_NEWS_VWAP_LOSS"
        elif (intent.setup_family_id, intent.trigger_id) == ("SF_HIGH_OF_DAY_BREAK", "XL_HOD_BREAK"):
            failure_key, stop_reason, failure_reason = "prior_session_high", "REPLAY_NEWS_HOD_STOP", "REPLAY_NEWS_HOD_LOSS"
        elif intent.trigger_id == "XL_RANGE_BREAK" and intent.setup_family_id in {
            "SF_NEWS_SPIKE", "SF_EVENT_CONTINUATION", "SF_RANGE_EXPANSION", "SF_HALT_RESUME",
        }:
            failure_key, stop_reason, failure_reason = "range_high", "REPLAY_RANGE_LOW_STOP", "REPLAY_NEWS_RANGE_FAILURE"
        else:
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get("context_failure_level", (intent.setup_metadata or {}).get(failure_key)),
            stop_reason=stop_reason, failure_reason=failure_reason,
        )
