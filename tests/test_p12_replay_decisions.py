import json
from dataclasses import replace

from src.strategy.strategy_runner import StrategyRunner
from test_news_shock_replay import (
    _process, expansion_evidence, local_rectangle_expansion, measured_local_coil,
    measured_opening, news_rectangle,
)


def test_p12_reports_a_reason_per_typed_candidate_without_rejecting_a_later_valid_setup(
    news_rectangle, capsys,
):
    replay, quote, now = news_rectangle
    weak = replace(replay, candidate=replace(replay.candidate, rvol=1.1))
    invalid_news = replace(replay, news=replace(replay.news, verified_source=False))
    runner = StrategyRunner()
    intent, = _process(runner, replay, quote, now, watchlist=[invalid_news, weak, replay, replay])
    prefix = "[P12][REPLAY_DECISION] "
    rows = [json.loads(line[len(prefix):]) for line in capsys.readouterr().out.splitlines() if line.startswith(prefix)]
    assert [row["reason"] for row in rows] == [
        "NEWS_IDENTITY_OR_REVISION_INVALID", "INSUFFICIENT_RELATIVE_VOLUME",
        "SETUP_CONFIRMED", "ALREADY_ENTERED_SESSION",
    ]
    assert [row["decision"] for row in rows] == ["REJECTED", "REJECTED", "PROPOSED", "REJECTED"]
    assert rows[2]["decision_id"] == intent.decision_id
    assert rows[2]["family"] == intent.setup_family_id
    assert all(row["event_id"] == replay.news.evidence_id for row in rows)


def test_qualifying_families_share_one_entry_per_contract_and_session(news_rectangle):
    from datetime import timedelta

    from src.core.replay_engine import ReplayEngine
    from src.core.sim_market_replay import SimMarketCycle
    from src.strategies.event_news_shock_continuation.strategy import (
        NewsHighOfDayReplayCandidate, NewsRangeExpansionReplayCandidate,
    )

    candidate, quote, now = news_rectangle
    bars = list(candidate.history.bars)
    bars[0] = replace(bars[0], open=9.80, low=9.75, high=10.42, close=10.36)
    publication = bars[0].timestamp - timedelta(seconds=30)
    news = replace(candidate.news, published_at=publication, first_seen_at=publication + timedelta(seconds=1),
                   fetched_at=publication + timedelta(seconds=2))
    args = (candidate.candidate, replace(candidate.history, bars=tuple(bars)), candidate.target_r,
            candidate.maximum_hold, news, candidate.news_identity, publication + timedelta(seconds=3))
    hod = NewsHighOfDayReplayCandidate(*args)
    expansion = NewsRangeExpansionReplayCandidate(*args)

    for first, second, expected in (
        (hod, expansion, "SF_HIGH_OF_DAY_BREAK"), (expansion, hod, "SF_RANGE_EXPANSION"),
    ):
        for next_news in (news, replace(news, evidence_id="second-distinct-story")):
            next_candidate = replace(second, news=next_news)
            watchlist = (first, next_candidate)
            runner = StrategyRunner()
            intent, = _process(runner, first, quote, now, watchlist=watchlist)
            assert intent.setup_family_id == expected
            assert intent.setup_metadata["news_evidence_id"] == first.news.evidence_id
            assert not _process(runner, next_candidate, quote, now, watchlist=(next_candidate,))
            entry = SimMarketCycle(now, "RTH", "RTH_OPEN", watchlist, {quote.symbol: quote},
                                   {intent.decision_id: 2})
            trade, = ReplayEngine().replay_market_cycles(
                strategy_key="event_news_shock_continuation", cycles=(entry,), requested_quantity=4,
            )
            assert (trade.setup_family_id, trade.entry_filled, trade.initial_protection) == (expected, 2, 2)
