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


def _shadow_request(now, evidence):
    from src.strategies.regime_adaptive_meta_allocator.meta_policy import FixedBenchmark
    row = request(now, 'SMA_TREND', evidence)
    ids = ('P16', 'P17', 'P18', 'P19')
    perms = tuple(replace(row.permissions[0], sleeve=s, sim_ready=s != 'P19') for s in ids)
    fixed = FixedBenchmark(1000., tuple(zip(ids, (.5, .2, .1, .2))), row.policy_at)
    return replace(row, permissions=perms, returns=returns(ids, now), benchmark=fixed)


@pytest.mark.parametrize('state,expected', [
    ('RISK_ON', (350., 200., 100., 0.)),
    ('RISK_OFF', (125., 50., 25., 0.)),
])
def test_shadow_compares_same_qualified_sleeves_without_reallocating_disabled_cash(monkeypatch, state, expected):
    market, now = market_fixture('SMA_TREND', state)
    row = _shadow_request(now, market)
    runner = configured_runner(monkeypatch, now)
    decision = run(runner, row, now)
    report = decision.comparison
    assert decision.book is None and decision.transfers == ()
    assert tuple(dict(report.fixed_usd).values()) == pytest.approx(expected)
    assert report.fixed_cash_usd == pytest.approx(1000 - sum(expected))
    assert dict(report.adaptive_usd)['P19'] == 0
    assert report.adaptive_cash_usd == pytest.approx(0 if state == 'RISK_ON' else 750)
    assert sum(dict(report.delta_usd).values()) == pytest.approx(
        report.fixed_cash_usd - report.adaptive_cash_usd)
    ordinary = run(runner, replace(row, benchmark=None), now)
    assert ordinary == replace(decision, comparison=None)


def test_matching_issuer_caps_and_cash_mandates(monkeypatch):
    from src.strategies.regime_adaptive_meta_allocator.sleeve_weights import SleeveExposure
    market, now = market_fixture('SMA_TREND')
    row = _shadow_request(now, market)
    exposures = tuple(SleeveExposure(s, now, 'synthetic', ((42, 1.),)) for s in ('P16','P17','P18'))
    runner = configured_runner(monkeypatch, now)
    report = run(runner, replace(row, exposures=exposures, issuer_cap=.2), now).comparison
    assert report.fixed_cash_usd == pytest.approx(800)
    assert report.adaptive_cash_usd == pytest.approx(800)
    cash = run(runner, replace(row, weighting='CASH_RESERVE'), now).comparison
    assert cash.fixed_cash_usd == cash.adaptive_cash_usd == 1000


@pytest.mark.parametrize('fault', ['journal', 'future', 'nan', 'boolean', 'duplicate', 'foreign', 'missing', 'oversized'])
def test_unqualified_shadow_never_persists_or_leaks_previous_result(monkeypatch, tmp_path, fault):
    market, now = market_fixture('SMA_TREND')
    row = _shadow_request(now, market)
    runner = configured_runner(monkeypatch, now)
    assert run(runner, row, now).comparison
    file = tmp_path / 'shadow.db'
    b = row.benchmark
    parts = b.fractions
    if fault == 'journal':
        row = replace(row, execution=BookExecution(SleeveBook(1000.), (), file))
    elif fault == 'future':
        b = replace(b, fixed_at=now)
    elif fault == 'nan':
        b = replace(b, capital_usd=float('nan'))
    elif fault == 'boolean':
        b = replace(b, fractions=parts[:-1] + (('P19', False),))
    elif fault == 'duplicate':
        b = replace(b, fractions=parts + (('P17', 0.),))
    elif fault == 'foreign':
        b = replace(b, fractions=parts[:-1] + (('P20', .2),))
    elif fault == 'missing':
        b = replace(b, fractions=parts[:-1])
    else:
        b = replace(b, fractions=parts[:-1] + (('P19', .3),))
    assert run(runner, replace(row, benchmark=b), now) is None
    assert not file.exists()


def test_shadow_respects_drawdown_and_weight_changes_without_capital_recycling(monkeypatch):
    market, now = market_fixture('SMA_TREND')
    row = _shadow_request(now, market)
    rows = list(row.returns)
    last = max(i for i, observation in enumerate(rows) if observation.sleeve == 'P16')
    rows[last] = replace(rows[last], net_return=-.25)
    row = replace(row, pause_drawdown=.2, returns=tuple(rows))
    runner = configured_runner(monkeypatch, now)
    equal = run(runner, row, now).comparison
    adaptive = run(runner, replace(row, weighting='INVERSE_VOLATILITY'), now).comparison
    assert dict(equal.adaptive_usd)['P16'] == dict(equal.fixed_usd)['P16'] == 0
    assert equal.fixed_usd == adaptive.fixed_usd
    assert equal.adaptive_usd != adaptive.adaptive_usd
    assert equal.fixed_cash_usd == pytest.approx(700.)
    assert dict(equal.fixed_usd)['P17'] == 200.
