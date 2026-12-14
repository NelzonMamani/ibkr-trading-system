from dataclasses import replace
from datetime import timedelta

import pytest

from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.strategies.common.candles.candle_types import Candle
from src.strategies.event_news_shock_continuation.strategy import (
    NewsContextReplayCandidate, NewsReplayRevision, SecondaryNewsFact,
)
from src.strategy.strategy_runner import StrategyRunner
from test_news_shock_replay import STRATEGY_KEY, _process, news_rectangle
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_volatility_expansion_coil_replay import measured_local_coil
from test_volatility_expansion_range_replay import local_rectangle_expansion
from test_volatility_expansion_replay import expansion_evidence


def _context(fixture, setup):
    replay, quote, _ = fixture
    bars = list(replay.history.bars)
    op = bars[0].timestamp
    bars[0] = Candle(10.30, 10.43, 10.11, 10.40, 1000, op)
    if setup == "P12-S08":
        first = [Candle(10.11, 10.23, 10.08, 10.20, 1000, op + timedelta(minutes=i)) for i in range(5)]
        second = [Candle(10.23, 10.41, 10.12, 10.32, 1000, op + timedelta(minutes=i)) for i in range(5, 10)]
        bars = [*first, *second, *(replace(bar, timestamp=bar.timestamp + timedelta(minutes=9)) for bar in bars[1:])]
    story = replace(replay.news, headline="Order announced", duplicate_cluster_id="first",
                    published_at=op-timedelta(minutes=2), first_seen_at=op-timedelta(minutes=1, seconds=30),
                    fetched_at=op-timedelta(minutes=1, seconds=20))
    secondary = None
    if setup == "P12-S10":
        # Complete first impulse first, observe the follow-up, and only then form the base.
        bars.insert(1, Candle(10.35, 10.60, 10.25, 10.42, 1000, op+timedelta(minutes=1)))
        bars[2:] = [replace(bar, timestamp=bar.timestamp+timedelta(minutes=1)) for bar in bars[2:]]
        follow = replace(story, evidence_id="second-story", headline="Additional tranche awarded",
                         duplicate_cluster_id="second", published_at=op+timedelta(minutes=1),
                         first_seen_at=op+timedelta(minutes=1, seconds=1), fetched_at=op+timedelta(minutes=1, seconds=2))
        secondary = SecondaryNewsFact(replay.news_identity, story.evidence_id, follow,
                                     op+timedelta(minutes=1, seconds=5), "Additional tranche", "LONG")
    now = bars[-1].timestamp + timedelta(minutes=1, seconds=2)
    history = replace(replay.history, bars=tuple(bars), completed_at_utc=now.isoformat(),
                      request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat())
    quote = replace(quote, asof_utc=now, market_timestamp_utc=now-timedelta(seconds=1))
    row = replace(replay.candidate, prev_close=9.85)
    return (NewsContextReplayCandidate(row, history, replay.target_r, replay.maximum_hold,
            story, replay.news_identity, op-timedelta(minutes=1), setup, secondary), quote, now)


@pytest.mark.parametrize("setup", ["P12-S06", "P12-S08", "P12-S09", "P12-S10"])
def test_context_variants_enter_protect_and_exit(news_rectangle, setup):
    candidate, quote, now = _context(news_rectangle, setup)
    intent, = _process(StrategyRunner(), candidate, quote, now)
    assert (intent.setup_family_id, intent.trigger_id) == ("SF_EVENT_CONTINUATION", "XL_RANGE_BREAK")
    assert intent.setup_metadata["research_setup_id"] == setup
    entered = SimMarketCycle(now, "RTH", "RTH_OPEN", (candidate,), {quote.symbol: quote}, {intent.decision_id: 2})
    failure = intent.setup_metadata["context_failure_level"]
    bar = Candle(quote.ask, quote.ask+.05, failure-.02, failure-.01, 1000, now+timedelta(minutes=1))
    exit_cycle = SimMarketCycle(bar.timestamp+timedelta(minutes=1), "RTH", "RTH_OPEN",
                               exit_bars={intent.decision_id: SimReplayExitBar(candidate.candidate.con_id, bar)})
    trade, = ReplayEngine().replay_market_cycles(strategy_key=STRATEGY_KEY, cycles=(entered, exit_cycle),
                                                 requested_quantity=4)
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.remaining == 0 and trade.exit_reason == "REPLAY_NEWS_RANGE_FAILURE"


@pytest.mark.parametrize("setup", ["P12-S06", "P12-S08", "P12-S09", "P12-S10"])
def test_local_break_alone_cannot_pass_context(news_rectangle, setup):
    candidate, quote, now = _context(news_rectangle, setup)
    bars = list(candidate.history.bars)
    if setup == "P12-S06":
        bars[0] = replace(bars[0], high=10.95)
    elif setup == "P12-S08":
        bars[4] = replace(bars[4], high=10.75)
    elif setup == "P12-S09":
        candidate = replace(candidate, candidate=replace(candidate.candidate, prev_close=10.25))
    else:
        second = replace(candidate.secondary.news, duplicate_cluster_id=candidate.news.duplicate_cluster_id)
        candidate = replace(candidate, secondary=replace(candidate.secondary, news=second))
    assert not _process(StrategyRunner(), replace(candidate, history=replace(candidate.history, bars=tuple(bars))),
                        quote, now)


def test_second_article_withdrawal_blocks_same_cluster(news_rectangle):
    candidate, quote, now = _context(news_rectangle, "P12-S10")
    article = candidate.secondary.news
    notice = NewsReplayRevision(candidate.news_identity, article.evidence_id, article.observed_source, "WITHDRAWAL",
                                article.published_at + timedelta(seconds=8), article.published_at + timedelta(seconds=9))
    assert not _process(StrategyRunner(), replace(candidate, secondary_revisions=(notice,)), quote, now)


@pytest.mark.parametrize("fault", ["wrong_parent", "mismatched_contract", "unverified",
                                  "no_new_fact", "future_score", "secondary_precedes_first_impulse"])
def test_secondary_requires_distinct_material_and_point_in_time_receipt(news_rectangle, fault):
    candidate, quote, now = _context(news_rectangle, "P12-S10")
    event = candidate.secondary
    if fault == "wrong_parent":
        event = replace(event, parent_evidence_id="unrelated")
    elif fault == "mismatched_contract":
        event = replace(event, identity=replace(event.identity, con_id=43))
    elif fault == "unverified":
        event = replace(event, news=replace(event.news, verified_source=False))
    elif fault == "no_new_fact":
        event = replace(event, incremental_fact="unsubstantiated detail")
    elif fault == "future_score":
        event = replace(event, score_assessed_at=now)
    else:
        event = replace(event, news=replace(event.news, published_at=candidate.history.bars[0].timestamp))
    assert not _process(StrategyRunner(), replace(candidate, secondary=event), quote, now)


def test_gap_red_to_green_requires_a_separate_red_close_and_green_confirmation(news_rectangle):
    candidate, quote, now = _context(news_rectangle, "P12-S09-RED-TO-GREEN")
    bars = list(candidate.history.bars)
    session_open = bars[0].open
    bars[-2] = replace(bars[-2], close=session_open - .02)
    bars[-1] = replace(bars[-1], open=session_open - .01)
    candidate = replace(candidate, history=replace(candidate.history, bars=tuple(bars)))
    intent, = _process(StrategyRunner(), candidate, quote, now)
    assert intent.setup_metadata["research_setup_id"] == "P12-S09-RED-TO-GREEN"
    assert intent.setup_metadata["red_close"] < session_open < intent.entry_price
    assert intent.setup_metadata["session_open"] == session_open
    assert intent.stop_loss_price < session_open
    # Positive same-day returns against the prior close don't make a red close.
    bars[-2] = replace(bars[-2], close=session_open + .01)
    false_red = replace(candidate, history=replace(candidate.history, bars=tuple(bars)))
    assert not _process(StrategyRunner(), false_red, quote, now)
    assert _process(StrategyRunner(), replace(false_red, setup_code="P12-S09"), quote, now)
    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (candidate,), {quote.symbol: quote}, {intent.decision_id: 2})
    level = intent.setup_metadata["context_failure_level"]
    bar = Candle(quote.ask, quote.ask + .05, level - .02, level - .01, 1000, now + timedelta(minutes=1))
    closing = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
                             exit_bars={intent.decision_id: SimReplayExitBar(candidate.candidate.con_id, bar)})
    trade, = ReplayEngine().replay_market_cycles(strategy_key=STRATEGY_KEY, cycles=(entry, closing),
                                                 requested_quantity=4)
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.remaining == 0 and trade.exit_reason == "REPLAY_NEWS_RANGE_FAILURE"
