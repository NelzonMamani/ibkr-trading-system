from datetime import datetime, timedelta, timezone
from dataclasses import replace
import json
import pytest

from src.strategies.event_earnings_reaction.post_earnings_drift import (
    AnalystRevision, DriftClose, DriftEvidence, METHODS, QuarterlyEPS, drift_signal)
from test_opening_drive_strategy_modes import configure_measured_replay
from test_next_session_catalyst import receipt

NOW=datetime(2026,11,13,14,36,2,tzinfo=timezone.utc)


def drift_fixture(method, sign=1):
    before=NOW.replace(day=10,hour=21,minute=0,second=0)
    released=before+timedelta(hours=1)
    first,second=[before+timedelta(days=i) for i in (1,2)]
    initial=100 if method == 'PEAD_MUTED_THEN_CONFIRMED' else 100+sign*3
    closes=tuple(DriftClose(at,at,stock,100.) for at,stock in
                 ((before,100.),(first,initial),(second,initial+sign*2)))
    eps=tuple(QuarterlyEPS(80+i,1+i*.02+(.08 if i in (5,10) else 0),
                           released-timedelta(days=90*(12-i))) for i in range(12))
    revisions=tuple(AnalystRevision(str(i),93,1.,released-timedelta(days=3),1+sign*.2,first) for i in range(3))
    return DriftEvidence(42,'evt',released,released,released-timedelta(days=1),92,
                         1+sign,1.,10.,before,1001,'signed replay fixture',closes,
                         before+timedelta(days=3),before,eps,100+sign*5,100.,revisions)


def configure(monkeypatch):
    configure_measured_replay(monkeypatch,'event_earnings_reaction',
        MARKET_SESSION_COVERAGE=json.dumps(receipt('2026-11-02','2026-11-13')),
        MARKET_HOLIDAYS=set(),MARKET_HALF_DAYS=set())


def get(method,e):
    return drift_signal(method,e,con_id=42,event_id='evt',released_at=e.released_at,as_of=NOW)


@pytest.mark.parametrize('method', sorted(METHODS))
@pytest.mark.parametrize('sign,label', [(1,'LONG'),(-1,'BEARISH')])
def test_completed_drift_uses_prior_sessions(method,sign,label,monkeypatch):
    configure(monkeypatch)
    assert get(method,drift_fixture(method,sign)) == label


@pytest.mark.parametrize('defect',['unfiled','forecast_after','price_after','missing_session','stale','wrong_event','foreign',
                                    'conflicting_sales','unpaired_revision','double_count_analyst','flat_history'])
def test_rejects_bad_drift_evidence(defect,monkeypatch):
    configure(monkeypatch)
    method='PEAD_ANALYST_SURPRISE'
    e=drift_fixture(method)
    if defect=='unfiled': e=replace(e,actual_known_at=NOW+timedelta(seconds=1))
    if defect=='forecast_after': e=replace(e,forecast_known_at=e.released_at)
    if defect=='price_after': e=replace(e,price_known_at=e.released_at)
    if defect=='missing_session': e=replace(e,closes=e.closes[::2])
    if defect=='stale': e=replace(e,closes=e.closes[:-1])
    if defect=='wrong_event': e=replace(e,event_id='other')
    if defect=='foreign': e=replace(e,con_id=73)
    if defect=='conflicting_sales':
        method='PEAD_EPS_REVENUE_CONFIRMATION'
        e=replace(e,revenue=88)
    if defect in ('unpaired_revision','double_count_analyst'):
        method='PEAD_ANALYST_REVISION_BREADTH'
        r=e.revisions[0]
        e=replace(e,revisions=(replace(r,target_quarter=94) if defect=='unpaired_revision' else e.revisions[1],)+e.revisions[1:])
    if defect=='flat_history':
        method='PEAD_SEASONAL_SUE'
        e=replace(e,eps_history=tuple(replace(r,eps=1) for r in e.eps_history))
    assert get(method,e) is None
