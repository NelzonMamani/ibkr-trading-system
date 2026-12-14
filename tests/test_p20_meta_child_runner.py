from dataclasses import replace
from src.config.config_resolver import get_config
from test_opening_drive_strategy_modes import configure_measured_replay
from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.regime_adaptive_meta_allocator.child_budget import ChildBudget
from src.strategies.regime_adaptive_meta_allocator.meta_policy import BookExecution
from src.strategies.regime_adaptive_meta_allocator.sleeve_book import SleeveBook, SleeveMark
from test_p19_compounder_watchlist import compounder
from test_p20_market_regimes import market_fixture
from test_p20_meta_runner import configured_runner, request, run
from test_p20_sleeve_weights import returns


def test_measured_meta_runner_funds_real_child_then_partial_buy(compounder,monkeypatch,tmp_path):
    stock,quote,now=compounder
    file=tmp_path/'joined.db'
    market,_=market_fixture('SMA_TREND',as_of=now)
    row=request(now,'SMA_TREND',market)
    ids=('P01','P19')
    perms=tuple(replace(p,sleeve=s) for p,s in zip(row.permissions,ids))
    marks=tuple(SleeveMark(s,0,0,now,s) for s in ids)
    row=replace(row,permissions=perms,returns=returns(ids,now),budgets=tuple((s,.5) for s in ids),
                execution=BookExecution(SleeveBook(1000),marks,file,turnover_limit=1))
    child_coverage = get_config("MARKET_SESSION_COVERAGE")
    d=run(configured_runner(monkeypatch,now),row,now)
    configure_measured_replay(monkeypatch,"long_horizon_quality_compounder",
        MARKET_SESSION_COVERAGE=child_coverage,MARKET_HOLIDAYS=set(),MARKET_HALF_DAYS=set())
    assert d.state=='RISK_ON' and dict(d.book.balances)['P19']==350
    budget=ChildBudget(str(file),'P19',6,.01)
    idea,=StrategyRunner().process(strategy_key='long_horizon_quality_compounder',watchlist=[stock],
            snapshots={stock.symbol:quote},mode=RunMode.SIM,session_label='RTH',session_phase='RTH_OPEN',
            timestamp_utc=now.isoformat(),sleeve_budget=budget)
    assert idea.setup_metadata['p20_sleeve']=='P19'
    assert budget.update(idea.decision_id,'buy',as_of=now,quote=replace(quote,ask_size=3))==3


def test_lower_target_caps_child_spending_during_turnover_hold(compounder, tmp_path):
    from src.strategies.regime_adaptive_meta_allocator.sleeve_book import persist_rebalance
    stock,quote,now=compounder
    file=tmp_path/'target.db'
    book=SleeveBook(600.,(('P19',400.),))
    persist_rebalance(file,'cut',book,{'P19':.05},(SleeveMark('P19',400.,400.,now,'P19'),),
                      as_of=now,turnover_limit=0)
    def child(qty):
        return StrategyRunner().process(strategy_key='long_horizon_quality_compounder', watchlist=[stock],
            snapshots={stock.symbol:quote},mode=RunMode.SIM,session_label='RTH',session_phase='RTH_OPEN',
            timestamp_utc=now.isoformat(),sleeve_budget=ChildBudget(str(file),'P19',qty,.01))
    assert child(3) == []
    idea, = child(2)
    assert idea.setup_metadata['p20_reserved_shares'] == 2
