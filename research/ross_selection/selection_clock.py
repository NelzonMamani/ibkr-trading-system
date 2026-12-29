"""Point-in-time Ross selection routing. Scanner rank and strategy rank stay separate."""
from math import isfinite
from .ross_policy import select
from .engine1_news import apply_news,datetime,timezone
from .engine1_float import apply_float
from .engine1_rvol import apply_rvol, evaluate

def ranked(records,epoch,session):
    records=list(records)
    latest={};conflicts=set()
    for r in records:
        t=r.get('as_of');name=r.get('symbol')
        if not isinstance(name,str) or not name or type(t) not in (int,float) or not isfinite(t) or not 0<=epoch-t<=60:continue
        old=latest.get(name)
        if old is None or t>old['as_of']:
            latest[name]=r
            conflicts.discard(name)
        elif t==old['as_of'] and old!=r:
            conflicts.add(name)
    conflicts.update(conflicts_at(records,epoch))
    pool=[]
    for name,r in latest.items():
        if name in conflicts or r.get('session')!=session:continue
        if not evidence_ok(r):continue
        if 'engine1_volume' in r:
            identity=r['engine1_volume'].get('identity')
            if identity is not None and (len(identity)!=4 or identity[0]!=name or
                    ('con_id' in r and identity[1]!=r['con_id'])):continue
            r=apply_rvol(r,evaluate(frozen=round(r['as_of']*1_000_000),**r['engine1_volume']))
        if 'engine1_float' in r:
            try:r=apply_float(r)
            except (KeyError,ValueError,TypeError):continue
        if 'engine1_news' in r:
            if not r.get('con_id'):continue
            r=apply_news(r,datetime.fromtimestamp(r['as_of'],timezone.utc))
        if select(r)[0]:pool.append(r)
    pool.sort(key=lambda r:(-r['gain_pct'],-(r.get('rvol') or 0),-r.get('catalyst_relevance',0),r['symbol']))
    return [r['symbol'] for r in pool[:15]],{r['symbol']:r for r in pool[:5]}

def snapshot_record(row,session,float_cache=None,news_cache=None):
    """Translate partial historical evidence. Never convert raw research fields into verified inputs."""
    t=row.get('frozen_us')
    if t is None or t>row['entry_us'] or row['entry_us']-t>2000000:return None
    out=dict(symbol=row['symbol'],con_id=row.get('contract'),session=session,as_of=t/1000000,
             scanner_rank=row.get('scanner_rank'),quote_valid=row.get('quote_valid'),
             review_ready=row.get('ready') is True and row.get('scanner_agrees') is True)
    for k,status in [('price','price_status'),('gain_pct','gain_status')]:
        if row.get(status)=='PASS' and row.get(k):
            out[k]=float(row[k])
    if 'engine1_volume' in row:
        out['engine1_volume']=row['engine1_volume']
    if 'engine1_float' in row:out['engine1_float']=row['engine1_float']
    elif float_cache is not None:
        out['engine1_float']=dict(cache=float_cache,symbol=row['symbol'],con_id=row['contract'],
            cached_float_by_source=row.get('cached_float_by_source',row.get('cached_float')),
            confirmed=row.get('float_shares') if row.get('float_status')=='CORROBORATED' else None)
    if 'engine1_news' in row:out['engine1_news']=row['engine1_news']
    elif news_cache is not None:out['engine1_news']=dict(cache=news_cache)
    return out

def conflicts_at(records,epoch):
    """Reject identity collisions in the active time window, before ranking."""
    names={};contracts={};bad=set()
    for row in records:
        at=row.get('as_of');name=row.get('symbol')
        if type(at) not in (int,float) or not isfinite(at) or not 0<=epoch-at<=60:continue
        if not isinstance(name,str) or not name:continue
        if 'con_id' not in row:continue
        contract=row['con_id']
        if type(contract) is not int or contract<=0:
            bad.add(name);continue
        names.setdefault(name,set()).add(contract)
        contracts.setdefault(contract,set()).add(name)
    for group in contracts.values():
        if len(group)>1:bad.update(group)
    return bad|{n for n,ids in names.items() if len(ids)>1}

def evidence_ok(row):
    return (all(row.get(k,True) is True for k in ('quote_valid','review_ready','scanner_agrees'))
            and ('scanner_rank' not in row or type(row['scanner_rank']) is int and 1<=row['scanner_rank']<=50)
            and row.get('execution_allowed',False) is False)
