from pathlib import Path
import sys
if not __debug__:
    raise SystemExit('Run without -O so assertions are checked')
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from research.ross_selection.engine1_rvol import stamp, D, CumulativeHistory, evaluate, datetime
from research.ross_selection.selection_clock import ranked
from research.ross_selection.ross_policy import select
now=stamp('2026-12-29T15:00:00+00:00')
def sample(volume):
 return dict(raw=volume,receipt='2026-12-29T14:59:59+00:00',basis=(now,D(1000000)),status='UNCALIBRATED',history_status='UNVERIFIED_UNITS')
def row(v,**extras):
 return dict(dict(engine1_volume=sample(v),symbol='TEST',as_of=now/1e6,session='RTH',price=3,gain_pct=11,float_shares=15000000,catalyst=True),**extras)
def passed(r):return ranked([r],now/1e6,'RTH')[0]==['TEST']
for v,ok in [(None,True),(5000000,True),(2000000,True),(1999999,False),(0,False)]:
 assert passed(row(v))==ok
assert not passed(row(None,catalyst=False))
assert not passed(row(None,halted=True))
assert not passed(row(2000000,gain_pct=6))
assert passed(row(5000000,gain_pct=6))
assert not passed(row(5000000,quote_valid=False))
assert not passed(row(5000000,restricted=True))
assert not passed(row(5000000,execution_allowed=True))
for changes in [dict(receipt='2026-12-29T15:00:01+00:00'),dict(basis=(now+1,D(1))),dict(history_status='INCOMPLETE_ADV20'),dict(status='STALE_OR_INVALID'),dict(live_feed=False)]:
 assert evaluate(frozen=now,**dict(sample(5000000),**changes))[2] is None
assert evaluate(frozen=now,**sample(5000000))[2]==5
assert evaluate(frozen=now,**sample(2000000))[2]==2
print('19 checks passed')
h=CumulativeHistory()
key=('TEST',11,1,'12')
at=now-4000000
h.add(key,at,5000000)
h.add(key,now+1,6000000)
a=dict(sample(5000000),status='STALE_OR_INVALID',receipt='2026-12-29T14:59:56+00:00',history=h,identity=key,session_start=at)
def check(**changes):return evaluate(frozen=now,**dict(a,**changes))[2]
assert check()==5
assert passed(row(5000000,engine1_volume=a,gain_pct=6))
for changes in [dict(session_start=at+1),dict(identity=('TEST',11,1,'13')),dict(raw=4999999),dict(live_feed=False),dict(history_status='NO_HISTORY'),dict(receipt='2026-12-29T14:59:58+00:00'),dict(status='INVALID')]:
 assert check(**changes) is None
h.add(key,at-1,6000000)
assert check(session_start=at-2) is None
print('Fallback checks passed')
import tempfile
from research.ross_selection.adv_cache import AdvCache
with tempfile.TemporaryDirectory() as td:
 path=Path(td)/'cache.db'
 dates=['202611%02d'%i for i in range(1,21)]
 record=dict(symbol='TEST',con_id=11,requested_utc='2026-12-29T14:59:58+00:00',
    ended_utc='2026-12-29T14:59:59+00:00',state='COMPLETE',what='TRADES',use_rth=1,bar_size='1 day',
    items=[dict(date=date,volume=1000000,received_utc='2026-12-29T14:59:59+00:00') for date in dates])
 db=AdvCache(path)
 assert not db.record(record,dates,now)
 assert db.record(record,dates,now-3000000)
 db.close()
 db=AdvCache(path)
 assert db.lookup('TEST',11,dates,now)==(now-1000000,D(1000000))
 assert db.lookup('TEST',12,dates,now) is None
 assert db.lookup('TEST',11,dates,now-1000001) is None
 assert db.lookup('TEST',11,dates[1:]+['20261121'],now) is None
 def cachedrow(v,**extras):
    return row(v,engine1_volume=dict(sample(v),identity=key,history_status='NO_HISTORY',basis=None,adv_cache=db,dates=dates),**extras)
 assert passed(cachedrow(2000000))
 assert not passed(cachedrow(1999999))
 assert not passed(cachedrow(2000000,catalyst=False))
 db.close()
h=CumulativeHistory()
h.add(key,now-1500000,5000000)
b=dict(a,history=h,receipt='2026-12-29T14:59:58.500+00:00')
h.confirm(key,b['receipt'],5000000,now+1)
assert evaluate(**b,frozen=now)[2] is None
h.confirm(key,b['receipt'],5000000,now-1000000)
assert evaluate(**b,frozen=now)[2]==5
print('Cache and prior confirmation tests passed')
from research.ross_selection.adv_cache import HistoryPreloader
db=AdvCache(':memory:')
responses=iter([None,None,record])
loader=HistoryPreloader(db,lambda s,c:next(responses))
loader.enqueue([('TEST',11)]*2,dates,now-200000000)
assert loader.tick(now-160000000)=='retry'
assert loader.tick(now-150000000)=='idle'
assert loader.tick(now-130000000)=='retry'
assert loader.tick(now)=='stored'
loader.enqueue([('TEST',11)],dates,now-200000000)
assert loader.tick(now)=='idle'
assert evaluate(**dict(sample(5000000),basis=None,history_status=None,adv_cache=db,identity=key,dates=dates),frozen=now)[2]==5
db.close()
h=CumulativeHistory()
h.add(key,now-1500000,5000000)
b=dict(b,history=h)
assert evaluate(**dict(b,raw=None,receipt=None,status='MISSING'),frozen=now)[2]==5
assert evaluate(**dict(b,raw=None,receipt=None,status='INVALID'),frozen=now)[2] is None
assert evaluate(**dict(b,raw='malformed'),frozen=now)[2] is None
assert evaluate(**dict(b,session_start=now-1000000),frozen=now)[2] is None
assert not passed(row(5000000,engine1_volume=b,con_id=12))
h.add_rt(key,now+1,now,5000000)
assert evaluate(**b,frozen=now)[2] is None
h.add_rt(key,now-1400000,now-1450000,5000000)
assert evaluate(**b,frozen=now)[3]=='X1_RT_CONFIRMED'
h.add_rt(key,now-1300000,now-1400000,5000001)
assert evaluate(**b,frozen=now)[2] is None
print('Preload, retry, blank snapshot, identity and RT checks passed')
from research.ross_selection.engine1_float import FloatReceipts
fc=FloatReceipts()
def candidate(x,y,**kwargs):
 e=dict(symbol='TEST',con_id=11,cache=fc,cached_float_by_source={'FINVIZ':x,'STOCKANALYSIS':y})
 return row(kwargs.pop('v',5000000),con_id=11,engine1_float=e,**kwargs)
assert passed(candidate(2e6,20e6,v=2000000))
assert passed(candidate(21e6,50e6))
assert not passed(candidate(21e6,50e6,v=2000000))
assert not passed(candidate(51e6,52e6))
assert passed(candidate(None,None))
assert not passed(candidate(None,None,v=None))
assert not passed(candidate(19e6,21e6,gain_pct=6))
assert not passed(candidate(1e6,2e6,halted=True))
fc.add(dict(symbol='TEST',con_id=11,provider='FINVIZ',received_utc='2026-12-29T15:00:01+00:00',shares=15000000))
assert fc.resolve('TEST',11,now,{'STOCKANALYSIS':13000000})[1]=='SINGLE'
assert fc.resolve('TEST',11,now+1000000,{'STOCKANALYSIS':13000000})[0]=='STANDARD'
assert fc.resolve('TEST',12,now+1000000,{'STOCKANALYSIS':13000000})[1]=='SINGLE'
assert fc.resolve('TEST',11,now+86400000000,{'STOCKANALYSIS':13000000})[1]=='PRIOR_PAIR'
print('float integration passed')
assert passed(candidate(1e6,None))
assert not passed(candidate(1e6,None,v=2000000))
assert not passed(candidate(51000000,None))
assert fc.resolve('TEST',11,now+86400000000)[1]=='PRIOR_SINGLE'
assert fc.resolve('TEST',11,now+8*86400000000)[1]=='NO_SOURCE'
from research.ross_selection.action_news import ingest
ingest(fc,{'one':[dict(symbol='TEST',con_id=11,received_utc='2026-12-30T14:00:00+00:00',headlines=[dict(headline='Reverse stock split')])]})
assert fc.resolve('TEST',11,now+86400000000)[1]=='ACTION_REVIEW'
assert fc.resolve('TEST',11,now+80000000000)[1]=='PRIOR_SINGLE'
print('Prior-day and corporate action checks passed')
from research.ross_selection.selection_clock import snapshot_record
fc=FloatReceipts()
fc.external(dict(symbol='TEST',con_id=11,observations=[dict(symbol='TEST',con_id=11,provider='YAHOO',scope='SYMBOL_ONLY',status='OK',received_utc='2026-12-29T15:00:00+00:00',shares=3000000)]))
x=snapshot_record(dict(symbol='TEST',contract=11,frozen_us=now,entry_us=now,cached_float={'FINVIZ':25000000}),'RTH',fc)
from research.ross_selection.engine1_float import apply_float
assert apply_float(x)['float_reason']=='YAHOO_CONFLICT'
assert fc.resolve('TEST',11,now-1,{'FINVIZ':25000000})[1]=='SINGLE'
assert fc.resolve('TEST',11,now)[1]=='YAHOO_SINGLE'
assert fc.resolve('TEST',12,now,{'FINVIZ':25000000})[1]=='SINGLE'
print('Snapshot and Yahoo conflict checks passed')
assert apply_float(x)['float_shares']==3000000
assert fc.resolve('TEST',11,now,{'FINVIZ':25000000,'STOCKANALYSIS':12000000})==('STANDARD','YAHOO_CONFLICT')
assert passed(candidate(25000000,None))
assert not passed(candidate(25000000,None,v=2000000))
fc.action('TEST',11,now)
assert fc.resolve('TEST',11,now,{'FINVIZ':25000000})==('FLEXIBLE','SINGLE')
print('Yahoo preference checks passed')
from research.ross_selection.engine1_news import News,clock,lead
from datetime import timedelta
n=News()
t='2026-12-29T15:00:00+00:00'
headline=dict(evidence_id='h',headline='Sample Systems launches AI platform',published_at=t,fetched_at=t)
newsrow=dict(symbol='TEST',con_id=11,issuer='Sample Systems Inc',received_utc=t,batch_received=t,headlines=[headline])
n.add(newsrow);n.add(newsrow)
assert n.decision('TEST',11,clock(t))==('LEAD',['h'])
assert n.decision('TEST',11,clock(t)-timedelta(seconds=1))[0]=='NO_RESULT'
assert n.decision('TEST',11,clock(t)+timedelta(hours=7))[0]!='LEAD'
assert n.decision('TEST',12,clock(t))[0]=='NO_RESULT'
assert lead('Access Newswire Inc','Other Firm launches AI via Access Newswire') is None
a=row(5000000,con_id=11,engine1_news=dict(cache=n))
assert passed(a) and not passed(dict(a,gain_pct=6))
n.add(dict(newsrow,headlines=[dict(headline,headline='Sample Systems signs private placement')]))
assert not passed(a)
print('News checks passed')
from datetime import timezone
from research.ross_selection.engine1_news import apply_news
wire=dict(newsrow,headlines=[],ibkr_events=[dict(headline='{A:1}Press Release: Sample Systems announces FDA acceptance',article_sha256='w',published_raw='2026-12-29 14:59:00.0',received_utc=t)])
n=News();n.add(wire)
assert n.decision('TEST',11,clock(t))[0]=='EXPIRED_OR_UNTIMED'
n=News(timezone.utc);n.add(wire)
assert apply_news(dict(symbol='TEST',con_id=11,engine1_news=dict(cache=n)),clock(t))['catalyst_status']=='PROVISIONAL'
assert n.decision('TEST',11,clock(t)+timedelta(hours=6))[0]=='EXPIRED_OR_UNTIMED'
assert not lead('Sample Systems','Sample Systems paused due to volatility')
assert lead('Fictional Green Tech-CL A','Fictional Green Technologies expects 2026 revenue growth')=='GUIDANCE'
print('Timestamp and provisional checks passed')
from research.ross_selection.engine1_news import clinical_result
assert clinical_result('MOCK','Example Biosciences','MOCK jumps as Example reports durable response data for DrugX')
assert not clinical_result('OTHER','Example Biosciences','MOCK jumps as Example reports durable response data for DrugX')
assert not clinical_result('MOCK','Unrelated Inc','MOCK jumps as Example reports durable response data for DrugX')
n=News(timezone.utc,48)
n.add(newsrow)
t0=clock(t)
for h in (6,12,24,48):
    end=t0+timedelta(hours=h)
    assert n.evaluate('TEST',11,end,h)[2]==2**(-h/12)
    assert n.evaluate('TEST',11,end+timedelta(microseconds=1),h)[2]==0
    assert n.evaluate('TEST',11,t0-timedelta(microseconds=1),h)[2]==0
    assert n.evaluate('TEST',99,end,h)[2]==0
n.add(dict(newsrow,headlines=[dict(headline,headline='Sample Systems announces private placement')]))
assert n.evaluate('TEST',11,t0+timedelta(hours=47),48)[0]=='RISK_REVIEW'
n=News(timezone.utc)
def brandrow(title,mins):
    when=(t0+timedelta(minutes=mins)).isoformat()
    return dict(wire,batch_received=when,received_utc=when,ibkr_events=[dict(wire['ibkr_events'][0],
                article_sha256=str(mins),headline=title,published_raw=when,received_utc=when)])
n.add(brandrow('Test launches Test 45, a daily update',5))
assert not n.evaluate('TEST',11,t0+timedelta(minutes=6))[2]
n.add(brandrow('Sample Systems launches Test 45 daily fitness program',0))
assert n.evaluate('TEST',11,t0+timedelta(hours=6,minutes=3))[2]==2**(-6.05/12)
assert not n.evaluate('TEST',11,t0+timedelta(hours=6,minutes=6))[2]
print('Window, decay, issuer, repeat launch and risk tests passed')
# Earlier evidence stays eligible but loses the tie to a newer lead.
n=News(timezone.utc,48)
n.add(newsrow)
late=clock(t)+timedelta(hours=12)
n.add(dict(newsrow,symbol='ZZZ',con_id=12,received_utc=late.isoformat(),batch_received=late.isoformat(),
           headlines=[dict(headline,published_at=late.isoformat(),fetched_at=late.isoformat(),evidence_id='h2')]))
def candidate_at(sym,cid,gain):
    return dict(symbol=sym,con_id=cid,as_of=late.timestamp(),engine1_news=dict(cache=n),price=3,
                gain_pct=gain,session='RTH',volume=5000000,rvol=6,float_shares=15000000)
assert ranked([candidate_at('TEST',11,10),candidate_at('ZZZ',12,10)],late.timestamp(),'RTH')[0]==['ZZZ','TEST']
assert ranked([candidate_at('TEST',11,11),candidate_at('ZZZ',12,10)],late.timestamp(),'RTH')[0]==['TEST','ZZZ']
assert not ranked([candidate_at('ZZZ',12,7)],late.timestamp(),'RTH')[0]
print('Ranking and one-pillar checks passed')


def check_cumulative_conflicts():
    key=('TEST',11,1,'12')
    receipt='2026-12-29T14:59:59+00:00'
    end=stamp(receipt)
    start=end-1_000_000

    def result(history,value):
        return evaluate(value,receipt,end,(start,100),'UNCALIBRATED',
                        history=history,identity=key,session_start=start)[2]

    for values in [(400,500,500),(500,400,500),(500,500,400)]:
        history=CumulativeHistory()
        for value in values:
            history.add(key,end,value)
            history.add_rt(key,end,end,value)
        assert history.last(key,end,start) is None
        assert not history.agrees(key,start,end,end,500)
        assert result(history,500) is None
        assert not history.confirmed

    history=CumulativeHistory()
    assert result(history,500)==5  # First sample of a new segment.
    for _ in range(2):
        history.add(key,end,500)
        history.add_rt(key,end,end,500)
    assert result(history,500)==5
    assert history.agrees(key,start,end,end,500)
    assert result(history,499) is None
    assert result(history,501) is None

    # A late insert invalidates the cached maximum. Repeated decreases and
    # partial rebounds must not erase an earlier larger cumulative reading.
    for at,value in [(start,600),(start+1,450),(start+2,450),(end+1,600)]:
        history.add(key,at,value)
        history.add_rt(key,at,at,value)
    assert history.last(key,end+1,start)==(end+1,600)
    assert history.last(key,end,start) is None
    assert not history.agrees(key,start,end,end,500)
    assert result(history,500) is None
    assert history.last(key,end,end)==(end,500)  # New phase.
    assert history.agrees(key,end,end,end,500)
    assert history.last(key,start,start)==(start,600)
    assert history.last(key,start+2,start) is None
    assert history.last(key,end,start) is None


check_cumulative_conflicts()
print('Cumulative callback tie, decrease, recovery and snapshot checks passed')


def check_adv_ties():
    cache=AdvCache(':memory:')
    dates=[f'202611{day:02d}' for day in range(1,21)]
    start='2026-12-29T14:59:58+00:00'
    tied='2026-12-29T14:59:59+00:00'
    later='2026-12-29T15:00:00+00:00'

    def record_at(at,volume):
        record=dict(symbol='TEST',con_id=11,requested_utc=start,ended_utc=at,
                    state='COMPLETE',what='TRADES',use_rth=1,bar_size='1 day',
                    items=[dict(date=d,volume=volume,received_utc=at) for d in dates])
        assert cache.record(record,dates,stamp(start))

    try:
        record_at(start,'15')
        record_at(tied,'20')
        record_at(tied,'20.0')
        assert cache.lookup('TEST',11,dates,stamp(tied))==(stamp(tied),D(20))
        record_at(tied,'10')
        record_at(later,'30')
        assert cache.lookup('TEST',11,dates,stamp(tied)) is None
        assert cache.lookup('TEST',11,dates,stamp(tied)-1)==(stamp(start),D(15))
        assert cache.lookup('TEST',11,dates,stamp(later))==(stamp(later),D(30))
    finally:
        cache.close()


check_adv_ties()
print('ADV20 decimal tie and receipt boundary checks passed')
