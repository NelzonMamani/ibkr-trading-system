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
from src.strategies.event_news_shock_continuation.strategy import NewsShockReplayCandidate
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
