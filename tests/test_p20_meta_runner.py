from dataclasses import replace
from datetime import timedelta
import json

import pytest

from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.regime_adaptive_meta_allocator.meta_policy import (
    BookExecution, MetaRequest, SleevePermission,
)
from src.strategies.regime_adaptive_meta_allocator.sleeve_book import SleeveBook, SleeveMark
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay
from test_p20_market_regimes import market_fixture
from test_p20_sleeve_weights import returns


def configured_runner(monkeypatch, now):
    start = (now-timedelta(days=8)).date().isoformat()
    end = now.date().isoformat()
    configure_measured_replay(monkeypatch,'regime_adaptive_meta_allocator',
        MARKET_SESSION_COVERAGE=json.dumps(receipt(start,end)),
        MARKET_HOLIDAYS=set(),MARKET_HALF_DAYS=set())
    return StrategyRunner()


def request(now, method, evidence, *, weights='EQUAL_WEIGHT'):
    ids = ('P01','P02')
    start = now-timedelta(days=365)
    perm = tuple(SleevePermission(i,start,now+timedelta(days=1),('RISK_OFF','NEUTRAL','RISK_ON'),True,'fixture mandate') for i in ids)
    return MetaRequest(method,evidence,weights,perm,returns(ids,now),start,budgets=(('P01',.5),('P02',.5)))


def run(runner,row,now,mode=RunMode.SIM):
    instruments = runner.process(strategy_key='regime_adaptive_meta_allocator',watchlist=[row],snapshots={},
        mode=mode,session_label='RTH',session_phase='RTH_OPEN',timestamp_utc=now.isoformat())
    assert instruments == []
    return runner.last_meta_allocation


def test_decision_is_consumed_by_balanced_costed_sleeve_book(monkeypatch,tmp_path):
    panel,now = market_fixture('SMA_TREND')
    row = request(now,'SMA_TREND',panel)
    runner = configured_runner(monkeypatch,now)
    marks = tuple(SleeveMark(s,0,0,now,s) for s in ('P01','P02'))
    book = BookExecution(SleeveBook(1000.),marks,tmp_path/'sleeves.db',turnover_limit=1.,cost_bps=10)
    row = replace(row, execution=book,sleeve_cap=.4)
    d = run(runner,row,now)
    assert d.state=='RISK_ON' and d.family=='SF_MACRO_REGIME_SHIFT'
    actual = dict(d.book.balances)
    assert 399 < actual['P01'] <= 400 and len(d.transfers)==2
    assert d.book.cash + sum(actual.values())+d.book.fees == pytest.approx(1000.)
    assert run(configured_runner(monkeypatch,now),row,now)==d


@pytest.mark.parametrize('fault',['not_ready','expired','self','duplicate','future_policy','PAPER','LIVE','READ_ONLY'])
def test_permission_and_mode_controls(monkeypatch,fault):
    p,now = market_fixture('SMA_TREND')
    row = request(now,'SMA_TREND',p)
    runner = configured_runner(monkeypatch,now)
    assert run(runner,row,now).weights
    a,b = row.permissions
    mode = RunMode.SIM
    if fault == 'not_ready':
        row = replace(row,permissions=(replace(a,sim_ready=False),b))
    elif fault == 'expired':
        row = replace(row,permissions=(replace(a,valid_until=now),b))
    elif fault == 'self':
        row = replace(row,permissions=(replace(a,sleeve='P20'),b))
    elif fault == 'duplicate':
        row = replace(row,permissions=(a,a))
    elif fault == 'future_policy':
        row = replace(row,policy_at=now+timedelta(seconds=1))
    else:
        mode = RunMode[fault]
    result = run(runner,row,now,mode)
    assert result is None or result.cash_weight==1 and not result.weights


def test_unusable_sleeve_history_does_not_liquidate_existing_capital(monkeypatch, tmp_path):
    panel,now = market_fixture('SMA_TREND')
    row = request(now,'SMA_TREND',panel)
    held = SleeveBook(600.,(('P01',400.),))
    file = tmp_path/'guard.db'
    marks = (SleeveMark('P01',400.,400.,now,'P01'),)
    execution = BookExecution(held,marks,file,turnover_limit=1.)
    runner = configured_runner(monkeypatch,now)
    assert run(runner,replace(row,returns=(),execution=execution),now) is None
    assert not file.exists()
    cash = run(runner,replace(row,returns=(),execution=execution,weighting='CASH_RESERVE'),now)
    assert cash.book.cash == 1000 and not cash.book.balances
    assert cash.transfers[0].amount == -400


def test_revoking_one_mandate_recalls_only_free_capital_without_reweighting_survivor(monkeypatch,tmp_path):
    import sqlite3
    panel,now = market_fixture('SMA_TREND')
    row = request(now,'SMA_TREND',panel)
    held = SleeveBook(200.,(('P01',400.),('P02',400.)))
    marks = (SleeveMark('P01',400.,400.,now,'P01'),SleeveMark('P02',400.,300.,now,'P02'))
    file = tmp_path/'sleeves.db'
    execution = BookExecution(held,marks,file,turnover_limit=0.)
    a,b = row.permissions
    result = run(configured_runner(monkeypatch,now),
                 replace(row,permissions=(a,replace(b,sim_ready=False)),execution=execution),now)
    assert result.book.balances == (('P01',400.),('P02',100.))
    assert result.book.cash == 500. and result.transfers[0].sleeve == 'P02'
    with sqlite3.connect(file) as db:
        assert db.execute("SELECT enabled FROM p20_capacity WHERE sleeve='P02'").fetchone()==(0,)
