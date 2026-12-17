from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import sqlite3

import pytest
from test_p19_compounder_watchlist import compounder
from src.config.runtime_config import RunMode
from src.domain.market_snapshot import MarketSnapshot
from src.models.data_models import TradeIntent
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.regime_adaptive_meta_allocator.child_budget import ChildBudget
from src.strategies.regime_adaptive_meta_allocator.sleeve_book import SleeveBook, SleeveMark, persist_rebalance


def test_normal_runner_child_budget_partial_fill_and_release(compounder,tmp_path):
    candidate,q,now=compounder
    path=tmp_path/'fund.db'
    capital=SleeveBook(1000)
    stamp=now-timedelta(seconds=1)
    persist_rebalance(path,'allocation',capital,{'P19':.2},[SleeveMark('P19',0,0,stamp,'P19')],as_of=stamp)
    def run(budget):
        return StrategyRunner().process(strategy_key='long_horizon_quality_compounder',watchlist=[candidate],
                  snapshots={candidate.symbol:q},mode=RunMode.SIM,session_label='RTH',session_phase='RTH_OPEN',
                  timestamp_utc=now.isoformat(),sleeve_budget=budget)
    budget=ChildBudget(str(path),'P19',8,.01)
    assert not run(replace(budget,sleeve='P01'))
    assert not run(replace(budget,shares=10))
    idea, = run(budget)
    assert idea.setup_metadata['p20_reserved_shares']==8
    q=replace(q,ask_size=3)
    assert budget.update(idea.decision_id,'first-part',quote=q,as_of=now)==3
    assert budget.update(idea.decision_id,'first-part',quote=q,as_of=now)==3
    assert budget.update(idea.decision_id,'same-depth',quote=q,as_of=now)==0
    assert budget.update(idea.decision_id,'release',release=True,as_of=now)==0
    later=now+timedelta(days=1)
    state,moves=persist_rebalance(path,'recall',capital,{},[SleeveMark('P19',200,200,later,'P19')],
                                  forced_exit=('P19',),as_of=later)
    assert dict(state.balances)['P19']==pytest.approx(3*(q.ask+.01))
    assert -moves[0].amount==pytest.approx(200-3*(q.ask+.01))


def test_concurrent_distinct_intents_cannot_spend_same_budget(compounder,tmp_path):
    row,q,now=compounder
    idea,=StrategyRunner().process(strategy_key='long_horizon_quality_compounder',watchlist=[row],
            snapshots={row.symbol:q},mode=RunMode.SIM,session_label='RTH',session_phase='RTH_OPEN',
            timestamp_utc=now.isoformat())
    path=tmp_path/'two.db'
    persist_rebalance(path,'allocate',SleeveBook(1000),{'P19':.2},[SleeveMark('P19',0,0,now,'P19')],as_of=now)
    budget=ChildBudget(str(path),'P19',8)
    def reserve(key):
        return budget.admit('long_horizon_quality_compounder',replace(idea,decision_id=key),q,now)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(reserve,['a','b']))
    assert sum(r is not None for r in results)==1
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT COUNT(*) FROM p20_child').fetchone()==(1,)


def test_owned_liquidation_cannot_recall_before_settlement(compounder,tmp_path):
    candidate,q,now=compounder
    path=tmp_path/'sale.db'
    initial=SleeveBook(1000)
    persist_rebalance(path,'open',initial,{'P19':.2},[SleeveMark('P19',0,0,now,'P19')],as_of=now)
    budget=ChildBudget(str(path),'P19',3)
    idea,=StrategyRunner().process(strategy_key='long_horizon_quality_compounder',watchlist=[candidate],
            snapshots={candidate.symbol:q},mode=RunMode.SIM,session_label='RTH',session_phase='RTH_OPEN',
            timestamp_utc=now.isoformat(),sleeve_budget=budget)
    assert budget.update(idea.decision_id,'buy',as_of=now,quote=q)==3
    mark_at=now+timedelta(microseconds=1)
    persist_rebalance(path,'marked',initial,{'P19':.2},[SleeveMark('P19',200,200,mark_at,'P19')],as_of=mark_at)
    with pytest.raises(ValueError):
        budget.close(idea.decision_id,'retroactive',shares=3,quote=q,as_of=now,settles_at=now+timedelta(days=1))
    sold=now+timedelta(seconds=1)
    sell=replace(q,bid=19.,ask=19.02,asof_utc=sold,market_timestamp_utc=sold)
    due=sold+timedelta(days=1)
    assert budget.close(idea.decision_id,'sell',shares=3,quote=sell,as_of=sold,settles_at=due)==3
    assert budget.close(idea.decision_id,'sell',shares=3,quote=sell,as_of=sold,settles_at=due)==3
    with pytest.raises(ValueError):
        budget.close(idea.decision_id,'oversell',shares=1,quote=sell,as_of=sold,settles_at=due)
    m=SleeveMark('P19',200,200,sold,'P19')
    first,_=persist_rebalance(path,'before',initial,{},[m],as_of=sold,forced_exit=('P19',))
    assert dict(first.balances)['P19']==pytest.approx(3*q.ask)
    # P&L on these sales is reconciled by the journal. Ordinary mark.pnl is for other sleeve activity.
    final,_=persist_rebalance(path,'settled',initial,{},[replace(m,nav=57,available=57,as_of=due)],
                              as_of=due,forced_exit=('P19',))
    assert final.balances==() and final.cash==pytest.approx(1000+3*(19-q.ask))


def test_permission_expiry_blocks_previously_reserved_buy(compounder,tmp_path):
    candidate,q,now=compounder
    due=now+timedelta(seconds=2)
    path=tmp_path/'expiry.db'
    persist_rebalance(path,'open',SleeveBook(1000),{'P19':.2},[SleeveMark('P19',0,0,now,'P19')],
                      as_of=now,permission_ends={'P19':due})
    budget=ChildBudget(str(path),'P19',3)
    idea,=StrategyRunner().process(strategy_key='long_horizon_quality_compounder',watchlist=[candidate],
            snapshots={candidate.symbol:q},mode=RunMode.SIM,session_label='RTH',session_phase='RTH_OPEN',
            timestamp_utc=now.isoformat(),sleeve_budget=budget)
    q=replace(q,asof_utc=due,market_timestamp_utc=due)
    with pytest.raises(ValueError):
        budget.update(idea.decision_id,'too-late',as_of=due,quote=q)
    assert budget.update(idea.decision_id,'cancel',as_of=due,release=True)==0


def test_recall_releases_unfilled_reservations_in_same_decision(compounder,tmp_path):
    candidate,q,now=compounder
    now=now.replace(microsecond=1)
    q=replace(q,asof_utc=now,market_timestamp_utc=now)
    path=tmp_path/'recall.db'
    initial=SleeveBook(1000)
    start=now-timedelta(seconds=1)
    persist_rebalance(path,'open',initial,{'P19':.2},[SleeveMark('P19',0,0,start,'P19')],as_of=start)
    budget=ChildBudget(str(path),'P19',3)
    idea,=StrategyRunner().process(strategy_key='long_horizon_quality_compounder',watchlist=[candidate],
            snapshots={candidate.symbol:q},mode=RunMode.SIM,session_label='RTH',session_phase='RTH_OPEN',
            timestamp_utc=now.isoformat(),sleeve_budget=budget)
    # SQLite julianday rounds timestamps to milliseconds. An earlier recall
    # must leave the later reservation and its journal untouched.
    early=now-timedelta(microseconds=1)
    with pytest.raises(ValueError,match="budget predates a child action"):
        persist_rebalance(path,'recall',initial,{},[SleeveMark('P19',200,200,early,'P19')],
                          forced_exit=('P19',),as_of=early)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT remaining FROM p20_child").fetchall()==[(3,)]
        assert db.execute("SELECT decision FROM p20_receipt").fetchall()==[('open',)]
    later=now
    flat,moves=persist_rebalance(path,'recall',initial,{},[SleeveMark('P19',200,200,later,'P19')],
                                 forced_exit=('P19',),as_of=later)
    assert flat.cash==1000 and not flat.balances
    with pytest.raises(ValueError):
        budget.update(idea.decision_id,'revoked',as_of=later,quote=q)


@pytest.mark.parametrize("sleeve, key, owner", [
    ("P12", "event_news_shock_continuation", "EventNewsShockContinuationStrategy"),
    ("P13", "volatility_contraction_breakout", "VolatilityContractionBreakoutStrategy"),
])
def test_trigger_completion_can_fund_measured_replay(compounder, tmp_path, sleeve, key, owner):
    row, quote, now = compounder
    template, = StrategyRunner().process(
        strategy_key="long_horizon_quality_compounder", watchlist=[row],
        snapshots={row.symbol: quote}, mode=RunMode.SIM, session_label="RTH",
        session_phase="RTH_OPEN", timestamp_utc=now.isoformat(),
    )
    path = tmp_path / "trigger.db"
    mark = SleeveMark(sleeve, 0, 0, now, sleeve)
    persist_rebalance(path, "allocate", SleeveBook(1000), {sleeve: .2}, [mark], as_of=now)
    budget = ChildBudget(str(path), sleeve, 1)
    metadata = dict(template.setup_metadata, trigger_completed_at_utc=now.isoformat())
    metadata.pop("decision_at", None)
    idea = replace(template, strategy_name=owner, setup_metadata=metadata)
    for invalid in ({"decision_at": "invalid"}, {"trigger_completed_at_utc": (now + timedelta(seconds=1)).isoformat()}):
        rejected = replace(idea, setup_metadata={**metadata, **invalid})
        assert budget.admit(key, rejected, quote, now) is None
    assert budget.admit(key, idea, quote, now) is not None


def test_cross_sleeve_handoff_cannot_backdate_freed_capacity(tmp_path):
    from datetime import datetime, timezone
    from src.domain.market_snapshot import MarketSnapshot
    from src.models.data_models import TradeIntent

    now = datetime(2026, 12, 14, 15, tzinfo=timezone.utc)
    later = now + timedelta(seconds=1)
    path = tmp_path / "handoff.db"
    targets = {"P02": .1, "P03": .1}
    persist_rebalance(path, "allocate", SleeveBook(1000), targets,
                      [SleeveMark(s, 0, 0, now, s) for s in targets], as_of=now)
    quote = MarketSnapshot("DEMO", 9.99, 10, 10, now, con_id=73,
                           market_timestamp_utc=now, snapshot_complete=True, ask_size=10)
    intent = TradeIntent("DEMO", "LONG", "StatisticalIntradayMomentum", .8, "fixture",
                         synthetic=True, decision_id="first",
                         setup_metadata={"con_id": 73, "decision_at": now.isoformat()})
    first = ChildBudget(str(path), "P02", 1)
    assert first.admit("statistical_intraday_momentum", intent, quote, now)
    other = replace(intent, decision_id="second", strategy_name="MeanReversionStrategy")
    second = ChildBudget(str(path), "P03", 1)
    assert second.admit("mean_reversion", other, quote, now) is None
    first.update("first", "cancel", as_of=later, release=True)
    # A rejected request cannot learn about a cancellation in its future.
    assert second.admit("mean_reversion", other, quote, now) is None
    # Reusing the same sleeve's freed capital for a different contract also
    # requires the release to have happened by admission time.
    different = replace(intent, decision_id="third", setup_metadata={
        "con_id": 74, "decision_at": now.isoformat(),
    })
    all_cash = ChildBudget(str(path), "P02", 10)
    assert all_cash.admit("statistical_intraday_momentum", different, replace(quote, con_id=74), now) is None
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT decision FROM p20_child").fetchall() == [("first",)]
    next_quote = replace(quote, asof_utc=later, market_timestamp_utc=later)
    next_idea = replace(other, setup_metadata={"con_id": 73, "decision_at": later.isoformat()})
    assert second.admit("mean_reversion", next_idea, next_quote, later)
    assert all_cash.admit("statistical_intraday_momentum", different, replace(next_quote, con_id=74), later)
    # An existing decision must not appear funded before its first reservation.
    assert all_cash.admit("statistical_intraday_momentum", different, replace(quote, con_id=74), now) is None
    assert all_cash.admit("statistical_intraday_momentum", different, replace(next_quote, con_id=74), later)



@pytest.mark.parametrize(
    ("shares", "ask"), [(10**400, 20.), (2**63, 1e-20)],
    ids=["reserve-overflow", "sqlite-integer-overflow"],
)
def test_child_budget_refuses_unrepresentable_shares_without_writing(tmp_path, shares, ask):
    now = datetime(2026, 12, 16, 15, tzinfo=timezone.utc)
    stamp = now - timedelta(seconds=1)
    path = tmp_path / "fund.db"
    persist_rebalance(path, "allocation", SleeveBook(1000), {"P19": .2},
                      [SleeveMark("P19", 0, 0, stamp, "P19")], as_of=stamp)
    quote = MarketSnapshot("FIX", ask, ask, ask, now, market_timestamp_utc=now,
                           snapshot_complete=True, ask_size=100, con_id=7)
    intent = TradeIntent("FIX", "LONG", "LongHorizonQualityCompounderStrategy", 1., "fixture",
                         decision_id="synthetic-1", synthetic=True,
                         setup_metadata={"con_id": 7, "decision_at": now.isoformat()})
    strategy = "long_horizon_quality_compounder"
    before = path.read_bytes()
    assert ChildBudget(str(path), "P19", shares).admit(strategy, intent, quote, now) is None
    assert path.read_bytes() == before
    assert ChildBudget(str(path), "P19", 8).admit(strategy, intent, quote, now) is not None
