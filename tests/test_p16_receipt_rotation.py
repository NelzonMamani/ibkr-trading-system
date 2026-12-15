from dataclasses import replace
from datetime import timedelta

from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.cross_sectional_relative_strength_rotation.rotation_research import (
    LEADER, WEAK, MemberHistory, RotationRequest, measure_rotation, execute_rotation,
)
from src.strategies.cross_sectional_relative_strength_rotation.portfolio import RotationBook, RotationQuote
from src.strategies.cross_sectional_relative_strength_rotation.strategy import CrossSectionalRelativeStrengthRotationStrategy
from test_relative_strength_rotation_replay import rotation
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import measured_opening


def make(members, family=LEADER):
    rows = tuple(MemberHistory(m.candidate, m.daily_history) for m in members)
    return RotationRequest(rows, frozenset(r.candidate.con_id for r in rows),
                           rows[0].daily_history[-1].timestamp, family, "VOL_ADJUSTED_20")


def test_complete_monthly_selection_and_actual_portfolio(rotation):
    a,b,_,now=rotation
    req = make([a,b])
    strategy = CrossSectionalRelativeStrengthRotationStrategy()
    def observe(mode):
        strategy.process_watchlist(watchlist=[req],snapshots={},session_label="RTH",timestamp_utc=now.isoformat(),
                                   mode=mode,session_phase="RTH_OPEN")
        return strategy.last_rotation_selection
    pick = observe(RunMode.SIM)
    assert pick.ranked == (42,73)
    with_prices=[RotationQuote(42,now,9.99,10,100,100),RotationQuote(73,now,9.99,10,100,100)]
    book = execute_rotation(pick,RotationBook(100),with_prices,as_of=now).book
    assert book.holdings == ((42,10),)
    assert observe(RunMode.PAPER) is None
    weak = measure_rotation(replace(req,family=WEAK),now)
    start_book = RotationBook(100.,((42,2),(73,4)), unsettled=((None,50.),))
    end = execute_rotation(weak,start_book,with_prices,as_of=now)
    assert end.book.holdings == ((42,2),)
    assert end.fills[0].shares == -4
    assert sum(v for _,v in end.book.unsettled) == 50. + 4 * 9.99


def test_registered_rotation_rejects_float_ids_in_the_declared_membership(rotation):
    leader, peer, _, now = rotation
    request = make([leader, peer])
    invalid = replace(request, declared_ids=frozenset((42.0, 73)))
    runner = StrategyRunner()
    strategy = next(s for s in runner.strategies if isinstance(s, CrossSectionalRelativeStrengthRotationStrategy))

    for row, expected_ranking in ((invalid, None), (request, (42, 73))):
        assert runner.process(
            strategy_key="cross_sectional_relative_strength_rotation", watchlist=[row], snapshots={},
            session_label="RTH", timestamp_utc=now.isoformat(), mode=RunMode.SIM, session_phase="RTH_OPEN",
        ) == []
        selection = strategy.last_rotation_selection
        assert (selection.ranked if selection is not None else None) == expected_ranking


def test_invalid_or_late_membership_and_missing_return_history(rotation):
    a,b,_,now=rotation
    req=make([a,b])
    for changed in (replace(req,membership_known_at=now), replace(req,members=(req.members[0],)),
                    replace(req,method="MOMENTUM_12_1"), replace(req,regime="MARKET_TREND_200"),
                    replace(req,regime="unknown"), replace(req,leadership="made_up")):
        assert measure_rotation(changed,now) is None


def test_receipt_bound_breadth_transition_reduces_through_persistent_book(rotation,monkeypatch,tmp_path):
    from datetime import date, datetime, time
    import json
    from test_relative_strength_rotation_replay import NEW_YORK, configure_measured_replay, STRATEGY_KEY
    from src.strategies.cross_sectional_relative_strength_rotation.rotation_research import MACRO
    from src.strategies.cross_sectional_relative_strength_rotation.rotation_store import RotationStore
    a,b,_,now=rotation
    configure_measured_replay(monkeypatch,STRATEGY_KEY,
        MARKET_SESSION_COVERAGE=json.dumps(receipt("2025-11-01","2026-11-03")),MARKET_HOLIDAYS=set(),MARKET_HALF_DAYS=set())
    req = make([a,b], MACRO)
    rows=[]
    for member in req.members:
        bars=[]
        day=date(2025,11,3)
        while day < date(2026,11,1):
            if day.weekday()<5:
                price=100 + .01*len(bars)
                if day == date(2026,10,30):
                    price=95
                bar=member.daily_history[-1]
                bars.append(replace(bar,open=price,close=price,high=price+.01,low=price-.01,
                                    timestamp=datetime.combine(day,time(16),NEW_YORK)))
            day+=timedelta(days=1)
        rows.append(replace(member,daily_history=replace(member.daily_history,bars=tuple(bars))))
    req=replace(req,members=tuple(rows),membership_known_at=rows[0].daily_history[0].timestamp,
                method="RETURN_21",regime="BREADTH_DETERIORATION")
    pick=measure_rotation(req,now)
    assert pick.risk_off and not pick.ranked
    assert measure_rotation(replace(req,regime="BREADTH_RECOVERY"),now) is None
    store=RotationStore(tmp_path/"p16.sqlite",initial_cash=100)
    store.rebalance((42,),[RotationQuote(42,now-timedelta(days=1),9,10,100,100)],
                    ranked_at=now-timedelta(days=2),as_of=now-timedelta(days=1),target_count=1,exit_rank=1)
    sale=store.execute_selection(pick,[RotationQuote(42,now,9,10,100,100)],as_of=now)
    assert sale.fills[0].shares == -10 and not sale.book.holdings
    assert RotationStore(tmp_path/"p16.sqlite",initial_cash=100).book() == sale.book
