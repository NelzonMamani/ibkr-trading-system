from datetime import datetime,timedelta,timezone
from dataclasses import dataclass, replace
from types import SimpleNamespace
import pytest
from src.strategies.event_earnings_reaction.intraday_release import METHODS, TradeResumption, reaction_bars, detect

OPEN=datetime(2026,11,2,14,30,tzinfo=timezone.utc)
M=timedelta(minutes=1)


@dataclass(frozen=True)
class Bar:
    timestamp: datetime
    open: float=100
    high: float=101
    low: float=99
    close: float=100
    volume: int=200


def sample(m='HALT_REOPEN_BREAK',side='LONG'):
    event=SimpleNamespace(event_id='earn',symbol='TEST',con_id=42,released_at=OPEN+90*M,observed_at=OPEN+90*M)
    start=event.observed_at
    resume=None
    if m=='HALT_REOPEN_BREAK':
        start+=5*M
        resume=TradeResumption('earn','TEST',42,'listing exchange + first trade', event.released_at-M,start,start,100)
    bars=[Bar(start+i*M) for i in range(6)]
    bars[-1]=replace(bars[-1],high=105,close=104) if side=='LONG' else replace(bars[-1],low=95,close=96)
    return event,resume,bars,start+6*M


def select(m,event,r,bars,now):
    return reaction_bars(m,bars,event=event,resumption=r,as_of=now,session_open=OPEN,session_close=OPEN+390*M)


@pytest.mark.parametrize('method',sorted(METHODS))
@pytest.mark.parametrize('side',['LONG','SHORT'])
def test_fresh_break_after_actual_trading(method,side):
    event,r,bars,now=sample(method,side)
    after=select(method,event,r,bars,now)
    assert detect(method,after,event=event,resumption=r,as_of=now,previous_close=100).direction==side


@pytest.mark.parametrize('bad',['late','foreign','missing','during_halt','stale','absent_trade','opening','gap'])
def test_rejects_unproven_resumption(bad):
    method='HALT_REOPEN_BREAK'
    event,r,bars,now=sample()
    if bad=='late': r=replace(r,observed_at=now+M)
    if bad=='foreign': r=replace(r,con_id=10)
    if bad=='missing': r=None
    if bad=='during_halt': bars.insert(0,Bar(event.observed_at))
    if bad=='stale': now+=4*M
    if bad=='absent_trade': r=replace(r,first_trade_price=0)
    if bad=='opening': event.released_at=OPEN
    if bad=='gap': bars.pop(2)
    assert not select(method,event,r,bars,now)
