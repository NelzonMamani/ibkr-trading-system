from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayEntryFill, SimReplayExitBar
from src.news.news_intelligence_contract import NewsEvidence
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.event_news_shock_continuation.strategy import (
    NewsShockReplayCandidate,
    NewsVwapReclaimReplayCandidate,
)
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_sim_market_replay import forbid_broker
from test_volatility_expansion_coil_replay import measured_local_coil
from test_volatility_expansion_range_replay import local_rectangle_expansion
from test_volatility_expansion_replay import expansion_evidence


STRATEGY_KEY = "event_news_shock_continuation"


@pytest.fixture
def news_rectangle(local_rectangle_expansion, monkeypatch):
    expansion, _, quote, now = local_rectangle_expansion
    configure_measured_replay(monkeypatch, STRATEGY_KEY)
    row = replace(expansion.candidate, prev_close=10.00)
    break_start = expansion.history.bars[-1].timestamp
    publication = break_start - timedelta(minutes=5)
    article = NewsEvidence(
        symbol=row.symbol, evidence_id="news-fixture", observed_source="replay-source",
        event_class="GUIDANCE", verified_source=True,
        is_qualifying_event_class=True, is_generic=False, dilution_or_offering=False, stale=False,
        published_at=publication, first_seen_at=publication + timedelta(seconds=2),
        fetched_at=publication + timedelta(seconds=5), heat_score=70.0, retrieval_status="available",
    )
    replay = NewsShockReplayCandidate(
        row, expansion.history, expansion.target_r, expansion.maximum_hold,
        article, expansion.history.contract_identity, publication + timedelta(seconds=6),
    )
    return replay, quote, now


def _process(runner, replay, quote, now, *, mode=RunMode.SIM, watchlist=None):
    return runner.process(
        strategy_key=STRATEGY_KEY, watchlist=watchlist if watchlist is not None else [replay],
        snapshots={replay.symbol: quote}, mode=mode, session_label="RTH", session_phase="RTH_OPEN",
        timestamp_utc=now.isoformat(),
    )


@pytest.mark.parametrize("changes", [
    {"symbol": "FOREIGN"}, {"verified_source": False}, {"evidence_id": ""},
    {"is_qualifying_event_class": False}, {"is_generic": True}, {"dilution_or_offering": True},
    {"heat_score": 69.99}, {"heat_score": 101.0}, {"retrieval_status": "partial"}, {"stale": True},
])
def test_typed_news_refuses_unqualified_receipts_without_proxy_fallback(news_rectangle, changes):
    replay, quote, now = news_rectangle
    bad = replace(replay, news=replace(replay.news, **changes))
    legacy = {"symbol": "DECOY", "news_score": 0.9, "pct_change": 8, "rvol": 3}
    runner = StrategyRunner()
    assert _process(runner, bad, quote, now, watchlist=[bad, legacy]) == []
    assert len(_process(runner, replay, quote, now)) == 1


@pytest.mark.parametrize("fault", ["wrong_contract", "late_fetch", "late_score", "old_event", "weak_bar", "weak_move"])
def test_news_requires_a_causal_contract_owned_breakout(news_rectangle, fault):
    replay, quote, now = news_rectangle
    break_start = replay.history.bars[-1].timestamp
    if fault == "wrong_contract":
        replay = replace(replay, news_identity=replace(replay.news_identity, con_id=replay.candidate.con_id + 1))
    elif fault == "late_fetch":
        replay = replace(replay, news=replace(replay.news, fetched_at=break_start + timedelta(seconds=1)))
    elif fault == "late_score":
        replay = replace(replay, score_assessed_at=break_start + timedelta(seconds=1))
    elif fault == "old_event":
        replay = replace(replay, news=replace(replay.news, published_at=now - timedelta(hours=4)))
    elif fault == "weak_bar":
        last = replace(replay.history.bars[-1], volume=100)
        replay = replace(replay, history=replace(replay.history, bars=(*replay.history.bars[:-1], last)))
    else:
        replay = replace(replay, candidate=replace(replay.candidate, prev_close=quote.last))
    assert _process(StrategyRunner(), replay, quote, now) == []


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_news_shock_replay_stays_in_sim(news_rectangle, mode):
    replay, quote, now = news_rectangle
    assert _process(StrategyRunner(), replay, quote, now, mode=mode) == []


def test_confirmed_news_rectangle_runs_through_the_shared_replay_owner(news_rectangle):
    replay, quote, now = news_rectangle
    runner = StrategyRunner()
    intent, = _process(runner, replay, quote, now)
    assert intent.synthetic and (intent.setup_family_id, intent.trigger_id) == ("SF_NEWS_SPIKE", "XL_RANGE_BREAK")
    assert intent.setup_metadata["news_evidence_id"] == replay.news.evidence_id
    assert intent.stop_loss_price == intent.invalidation_level == 10.10
    assert _process(runner, replay, quote, now) == []
    decision_id = intent.decision_id
    contract_id = replay.candidate.con_id
    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {quote.symbol: quote})
    fill = SimMarketCycle(now + timedelta(minutes=1), "RTH", "RTH_OPEN", later_entry_fills={
        decision_id: SimReplayEntryFill(contract_id, 2, quote.ask),
    })
    bar = Candle(10.53, 10.56, 10.39, 10.42, 1000, now + timedelta(minutes=2))
    exit_cycle = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN", exit_bars={
        decision_id: SimReplayExitBar(contract_id, bar),
    })

    def run(*cycles):
        trade, = ReplayEngine().replay_market_cycles(
            strategy_key=STRATEGY_KEY, cycles=cycles, requested_quantity=4,
        )
        return trade

    pending = run(entry)
    assert pending.state == PositionState.PENDING_ENTRY and pending.working_protection == 0
    protected = run(entry, fill)
    assert protected.state == PositionState.PARTIALLY_FILLED
    assert protected.entry_filled == protected.working_protection == 2
    closed = run(entry, fill, exit_cycle)
    assert closed.state == PositionState.CLOSED and closed.remaining == closed.working_protection == 0
    assert closed.exit_reason == "REPLAY_NEWS_RANGE_FAILURE"


@pytest.fixture
def news_vwap_reclaim(measured_opening, monkeypatch):
    opening, quote, _ = measured_opening
    configure_measured_replay(monkeypatch, STRATEGY_KEY)
    start = opening.history.bars[0].timestamp
    bars = (
        Candle(10.35, 10.40, 10.30, 10.38, 1000, start),
        Candle(10.36, 10.37, 10.20, 10.22, 1000, start + timedelta(minutes=1)),
        Candle(10.25, 10.45, 10.23, 10.40, 2000, start + timedelta(minutes=2)),
        Candle(10.44, 10.58, 10.39, 10.56, 3000, start + timedelta(minutes=3)),
    )
    now = start + timedelta(minutes=4, seconds=2)
    history = replace(opening.history, bars=bars,
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    row = replace(opening.candidate, prev_close=10.00)
    published = start - timedelta(minutes=1)
    news = NewsEvidence(
        symbol=row.symbol, evidence_id="news-vwap-fixture", observed_source="replay-source",
        event_class="GUIDANCE", verified_source=True, is_qualifying_event_class=True,
        is_generic=False, dilution_or_offering=False, stale=False, published_at=published,
        first_seen_at=published + timedelta(seconds=2), fetched_at=published + timedelta(seconds=5),
        heat_score=70.0, retrieval_status="available",
    )
    replay = NewsVwapReclaimReplayCandidate(
        row, history, opening.target_r, opening.maximum_hold, news, history.contract_identity,
        published + timedelta(seconds=6),
    )
    quote = replace(quote, last=10.56, bid=10.55, ask=10.57, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    return replay, quote, now


def test_news_vwap_reclaim_requires_continuation_and_owns_the_partial_fill_to_exit(news_vwap_reclaim):
    replay, quote, now = news_vwap_reclaim
    runner = StrategyRunner()
    before_confirmation = now - timedelta(minutes=1)
    early_history = replace(replay.history, bars=replay.history.bars[:-1],
                            request_dispatched_at_utc=(before_confirmation - timedelta(seconds=1)).isoformat(),
                            completed_at_utc=before_confirmation.isoformat())
    early_quote = replace(quote, last=10.40, bid=10.39, ask=10.41, asof_utc=before_confirmation,
                          market_timestamp_utc=before_confirmation - timedelta(seconds=1))
    assert not _process(runner, replace(replay, history=early_history), early_quote, before_confirmation)
    intent, = _process(runner, replay, quote, now)
    assert intent.synthetic and (intent.setup_family_id, intent.trigger_id) == ("SF_NEWS_SPIKE", "XL_VWAP_RECLAIM")
    assert intent.setup_metadata["news_evidence_id"] == replay.news.evidence_id
    assert intent.setup_metadata["advance_vwap"] == pytest.approx(10.36)
    assert intent.setup_metadata["vwap"] == pytest.approx(10.311667)
    assert intent.setup_metadata["reclaim_high"] == 10.45
    assert intent.stop_loss_price == intent.invalidation_level == 10.20
    assert not _process(runner, replay, quote, now)

    decision_id = intent.decision_id
    contract_id = replay.candidate.con_id
    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {quote.symbol: quote})
    fill = SimMarketCycle(now + timedelta(minutes=1), "RTH", "RTH_OPEN", later_entry_fills={
        decision_id: SimReplayEntryFill(contract_id, 2, quote.ask),
    })
    bar = Candle(10.45, 10.50, 10.25, 10.29, 1000, now + timedelta(minutes=2))
    exit_cycle = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN", exit_bars={
        decision_id: SimReplayExitBar(contract_id, bar),
    })
    trade, = ReplayEngine().replay_market_cycles(
        strategy_key=STRATEGY_KEY, cycles=(entry, fill, exit_cycle), requested_quantity=4,
    )
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.remaining == trade.working_protection == 0
    assert trade.exit_reason == "REPLAY_NEWS_VWAP_LOSS"


@pytest.mark.parametrize("fault", ["unverified_event", "late_score", "inside_quote", "lost_vwap",
                                   "wick_only", "no_volume_confirmation", "advance_below_own_vwap"])
def test_news_vwap_reclaim_refuses_substitute_evidence(news_vwap_reclaim, fault):
    replay, quote, now = news_vwap_reclaim
    bars = list(replay.history.bars)
    current = bars[-1]
    valid_replay, valid_quote = replay, quote
    if fault == "unverified_event":
        replay = replace(replay, news=replace(replay.news, verified_source=False))
    elif fault == "late_score":
        replay = replace(replay, score_assessed_at=replay.history.bars[0].timestamp + timedelta(seconds=1))
    elif fault == "inside_quote":
        quote = replace(quote, last=10.45, bid=10.44, ask=10.46)
    elif fault == "lost_vwap":
        current = replace(current, low=10.29)
    elif fault == "wick_only":
        current = replace(current, close=10.45)
    elif fault == "no_volume_confirmation":
        current = replace(current, volume=1000)
    else:
        # 10.36 closes below contemporaneous VWAP (10.366667) but
        # above the later sweep-weighted VWAP (10.315).
        bars[0] = replace(bars[0], open=10.40, high=10.44, close=10.36)
    bars[-1] = current
    replay = replace(replay, history=replace(replay.history, bars=tuple(bars)))
    runner = StrategyRunner()
    assert not _process(runner, replay, quote, now)
    assert len(_process(runner, valid_replay, valid_quote, now)) == 1


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_news_vwap_reclaim_is_sim_only(news_vwap_reclaim, mode):
    replay, quote, now = news_vwap_reclaim
    assert not _process(StrategyRunner(), replay, quote, now, mode=mode)


@pytest.mark.parametrize(("variant", "family", "trigger"), [
    ("continuation", "SF_EVENT_CONTINUATION", "XL_RANGE_BREAK"),
    ("expansion", "SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    ("hod", "SF_HIGH_OF_DAY_BREAK", "XL_HOD_BREAK"),
])
def test_named_news_setup_requires_its_measured_structure_and_manages_partial_fill(
    news_rectangle, variant, family, trigger,
):
    from src.strategies.event_news_shock_continuation.strategy import (
        NewsContinuationReplayCandidate, NewsRangeExpansionReplayCandidate, NewsHighOfDayReplayCandidate,
    )
    replay, quote, now = news_rectangle
    bars = list(replay.history.bars)
    bars[0] = replace(bars[0], open=9.80, low=9.75, high=10.42, close=10.36)
    publication = bars[0].timestamp - timedelta(seconds=30)
    article = replace(replay.news, published_at=publication, first_seen_at=publication + timedelta(seconds=1),
                      fetched_at=publication + timedelta(seconds=2))
    cls = {"continuation": NewsContinuationReplayCandidate, "expansion": NewsRangeExpansionReplayCandidate,
           "hod": NewsHighOfDayReplayCandidate}[variant]
    typed = cls(replay.candidate, replace(replay.history, bars=tuple(bars)), replay.target_r, replay.maximum_hold,
                article, replay.news_identity, publication + timedelta(seconds=3))
    runner = StrategyRunner()
    invalid = list(bars)
    if variant == "continuation":
        invalid[0] = replace(invalid[0], open=invalid[0].close)
    elif variant == "expansion":
        invalid[-1] = replace(invalid[-1], high=10.53, low=10.20)
    else:
        invalid[0] = replace(invalid[0], high=10.80)
    assert not _process(runner, replace(typed, history=replace(typed.history, bars=tuple(invalid))), quote, now)
    for mode in (RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY):
        assert not _process(runner, typed, quote, now, mode=mode)
    intent, = _process(runner, typed, quote, now)
    assert (intent.setup_family_id, intent.trigger_id) == (family, trigger)
    assert not _process(runner, typed, quote, now)

    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (typed,), {quote.symbol: quote}, {intent.decision_id: 2})
    bar = Candle(10.53, 10.56, 10.39, 10.42, 1000, now + timedelta(minutes=1))
    exit_cycle = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN", exit_bars={
        intent.decision_id: SimReplayExitBar(typed.candidate.con_id, bar),
    })
    trade, = ReplayEngine().replay_market_cycles(
        strategy_key=STRATEGY_KEY, cycles=(entry, exit_cycle), requested_quantity=4,
    )
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED
    assert trade.exit_reason == ("REPLAY_NEWS_HOD_LOSS" if variant == "hod" else "REPLAY_NEWS_RANGE_FAILURE")


@pytest.mark.parametrize("action", ["WITHDRAWAL", "CORRECTION"])
@pytest.mark.parametrize("reverse", [False, True])
def test_known_news_revision_vetoes_cluster_in_either_watchlist_order(news_rectangle, action, reverse):
    from src.strategies.event_news_shock_continuation.strategy import NewsReplayRevision

    replay, quote, now = news_rectangle
    news = replace(replay.news, duplicate_cluster_id="issuer-story")
    notice = NewsReplayRevision(replay.news_identity, news.evidence_id, news.observed_source, action,
                                now - timedelta(seconds=2), now)
    revised = replace(replay, news=news, revisions=(notice,))
    copy = replace(replay, news=replace(news, evidence_id="syndicated-copy"))
    runner = StrategyRunner()
    watchlist = [copy, revised] if reverse else [revised, copy]
    assert _process(runner, revised, quote, now, watchlist=watchlist) == []
    assert _process(runner, copy, quote, now) == []
    # An unrelated story remains eligible on the same contract.
    assert len(_process(runner, replace(replay, news=replace(news, evidence_id="independent", duplicate_cluster_id=None)), quote, now)) == 1


def test_future_or_foreign_withdrawal_cannot_poison_current_news(news_rectangle):
    from src.strategies.event_news_shock_continuation.strategy import NewsReplayRevision

    replay, quote, now = news_rectangle
    notice = NewsReplayRevision(replay.news_identity, replay.news.evidence_id, replay.news.observed_source,
                                "WITHDRAWAL", now, now + timedelta(seconds=1))
    assert len(_process(StrategyRunner(), replace(replay, revisions=(notice,)), quote, now)) == 1
    bad = replace(notice, identity=replace(replay.news_identity, con_id=replay.news_identity.con_id + 1), observed_at=now)
    runner = StrategyRunner()
    assert _process(runner, replace(replay, revisions=(bad,)), quote, now) == []
    assert len(_process(runner, replay, quote, now)) == 1


def test_research_breakout_stamp_requires_post_news_formation(news_rectangle):
    replay, quote, now = news_rectangle
    earlier = replay.history.bars[0].timestamp - timedelta(seconds=5)
    early_news = replace(replay.news, published_at=earlier, first_seen_at=earlier, fetched_at=earlier)
    trace, = _process(StrategyRunner(), replace(replay, news=early_news, score_assessed_at=earlier), quote, now)
    assert trace.setup_metadata["research_setup_id"] == "P12-S02"
    historical, = _process(StrategyRunner(), replay, quote, now)
    assert "research_setup_id" not in historical.setup_metadata


def test_vwap_hold_requires_prior_vwap_tests_and_manages_partial_fill(news_rectangle):
    from src.strategies.event_news_shock_continuation.strategy import NewsVwapHoldReplayCandidate

    replay, quote, now = news_rectangle
    bars = list(replay.history.bars)
    bars[0] = replace(bars[0], open=9.95, high=10.4, low=9.88, close=10.32)
    published = bars[0].timestamp - timedelta(seconds=10)
    event = replace(replay.news, published_at=published, first_seen_at=published, fetched_at=published)
    typed = NewsVwapHoldReplayCandidate(replay.candidate, replace(replay.history, bars=tuple(bars)),
                                        replay.target_r, replay.maximum_hold, event, replay.news_identity, published)
    invalid = list(bars)
    invalid[3] = replace(invalid[3], close=10.11)
    assert not _process(StrategyRunner(), replace(typed, history=replace(typed.history, bars=tuple(invalid))), quote, now)
    intent, = _process(StrategyRunner(), typed, quote, now)
    assert (intent.setup_family_id, intent.trigger_id) == ("SF_EVENT_CONTINUATION", "XL_RANGE_BREAK")
    assert (intent.setup_metadata["research_setup_id"], intent.setup_metadata["vwap_variant"]) == ("P12-S07", "HOLD")
    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (typed,), {typed.symbol: quote}, {intent.decision_id: 2})
    bar = Candle(10.53, 10.56, 10.39, 10.42, 1000, now + timedelta(minutes=1))
    exit_cycle = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
                                exit_bars={intent.decision_id: SimReplayExitBar(typed.candidate.con_id, bar)})
    trade, = ReplayEngine().replay_market_cycles(strategy_key=STRATEGY_KEY,
                                                 cycles=(entry, exit_cycle), requested_quantity=4)
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.exit_reason == "REPLAY_NEWS_RANGE_FAILURE"


def test_research_vwap_reclaim_is_separate_from_hold(news_vwap_reclaim):
    replay, quote, now = news_vwap_reclaim
    intent, = _process(StrategyRunner(), replay, quote, now)
    assert (intent.setup_metadata["research_setup_id"], intent.setup_metadata["vwap_variant"]) == ("P12-S07", "RECLAIM")


def test_event_anchored_vwap_excludes_the_mixed_publication_minute(news_vwap_reclaim):
    from src.strategies.event_news_shock_continuation.strategy import NewsEventAnchoredReclaimReplayCandidate

    original, quote, now = news_vwap_reclaim
    start = original.history.bars[0].timestamp
    shift = timedelta(minutes=1)
    bars = (Candle(11.9, 12.1, 11.8, 12.0, 100000, start),) + tuple(
        replace(bar, timestamp=bar.timestamp + shift) for bar in original.history.bars
    )
    now += shift
    published = start + timedelta(seconds=15)
    news = replace(original.news, published_at=published, first_seen_at=published + timedelta(seconds=2),
                   fetched_at=published + timedelta(seconds=5))
    history = replace(original.history, bars=bars, request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    quote = replace(quote, asof_utc=now, market_timestamp_utc=now - timedelta(seconds=1))
    session = replace(original, news=news, history=history, score_assessed_at=published + timedelta(seconds=6))
    anchored = NewsEventAnchoredReclaimReplayCandidate(
        session.candidate, session.history, session.target_r, session.maximum_hold, news,
        session.news_identity, session.score_assessed_at,
    )
    assert not _process(StrategyRunner(), session, quote, now)
    intent, = _process(StrategyRunner(), anchored, quote, now)
    assert intent.setup_metadata["vwap_variant"] == "EVENT_ANCHORED_RECLAIM"
    assert intent.setup_metadata["vwap_anchor_start_utc"] == (start + shift).isoformat()
    assert intent.setup_metadata["vwap"] == pytest.approx(10.311667)
    assert intent.stop_loss_price == 10.20
    # The first eligible bar must also be known before the ensuing structure.
    assert not _process(StrategyRunner(), replace(anchored, score_assessed_at=start + shift + timedelta(seconds=1)),
                        quote, now)


def test_exit_refuses_fill_before_entry_assessment(news_rectangle):
    from src.strategies.event_news_shock_continuation.strategy import EventNewsShockContinuationStrategy

    replay, quote, now = news_rectangle
    intent, = _process(StrategyRunner(), replay, quote, now)
    strategy = EventNewsShockContinuationStrategy()
    stop = intent.stop_loss_price
    bar = Candle(stop, stop + .01, stop - .01, stop, 100, now + timedelta(minutes=1))
    facts = dict(bar=bar, assessed_at=now + timedelta(minutes=2))
    assert strategy.replay_exit_reason(intent, filled_at=now, **facts)
    assert strategy.replay_exit_reason(intent, filled_at=now - timedelta(microseconds=1), **facts) is None
