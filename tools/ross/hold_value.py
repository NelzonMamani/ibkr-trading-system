"""At first 1R, estimate the incremental value of staying versus the next bid."""
import numpy as np
from tools.ross.bounce_study import trace
from tools.ross.pooled_forecasts import event, weights, FAMILIES
from tools.ross.recovery_policy import checkpoint
from tools.ross.continuation_lab import replay_path


def case(row,delay):
    cp=checkpoint(row)
    if not cp:
        return None
    path=row['path8']
    start,_,ask=path[0][:3]
    risk=ask-row['stop']
    early=None
    for now,bid,offer,*_ in trace(path,0):
        if now<=cp['at']:
            continue
        if bid<=row['stop'] or bid>=row['target'] or now-start>=30 or now>=cp['at']+delay:
            early=min(row['target'],bid)-ask
            break
    fixed=replay_path(row)['exits']['fixed']
    return dict(cid=row['cid'],edge=row['edge'],family=row['family'],symbol=row['symbol'],
                decision=row['decision'],at=cp['at'],early=early,fixed=fixed,risk=risk,
                x=cp['features']+[(row['target']-ask)/risk]+[int(row['family']==f) for f in FAMILIES])


def fit_value(train):
    from sklearn.linear_model import Ridge
    from sklearn.preprocessing import StandardScaler
    known=[r for r in train if None not in (r['fixed'],r['early'])]
    if len(set(map(event,known)))<25:
        return None
    x=[r['x'] for r in known]
    y=[(r['fixed']-r['early'])/r['risk'] for r in known]
    w=weights(known)
    sc=StandardScaler().fit(x,sample_weight=w)
    reg=Ridge(alpha=50).fit(sc.transform(x),y,sample_weight=w)
    return dict(n=len(known),mean=sc.mean_.tolist(),scale=sc.scale_.tolist(),
                bias=float(reg.intercept_),coef=reg.coef_.tolist())


def estimate(h,x):
    return float(((np.array(x)-h['mean'])/h['scale'])@h['coef']+h['bias'])


def summary(records):
    paired=[r for r in records if None not in (r['fixed'],r['early'])]
    delta=[(r['early']-r['fixed']) if r['take'] else 0 for r in paired]
    net=sum(r['fixed']-1 for r in paired)
    tickers=set(r['symbol'] for r in paired)
    return dict(total=len(records),paired=len(paired),fixed=net if paired else None,
                unconditional=sum(r['early']-1 for r in paired) if paired else None,
                selected=net+sum(delta) if paired else None,exits=sum(r['take'] for r in paired),
                improved=sum(x>0 for x in delta),worse=sum(x<0 for x in delta),
                worst_drop_symbol=min((sum(x for x,r in zip(delta,paired) if r['symbol']!=s)
                                       for s in tickers),default=None) if len(tickers)>1 else None)


def audit(rows,bounds,delay):
    data=[]
    for r in rows:
        if 'family' in r:
            c=case(r,delay)
            if c:data.append(c)
    # One decision per symbol/time, choosing the family before inspecting returns.
    unique={}
    for r in sorted(data,key=lambda x:FAMILIES.index(x['family'])):
        unique.setdefault(event(r),r)
    records=[]
    for cut,end in zip(bounds,bounds[1:]):
        h=fit_value([r for r in data if r['decision']+33<cut])
        if not h:continue
        for r in unique.values():
            if cut<=r['decision']<end:
                value=estimate(h,r['x'])
                records.append(dict(r,start=cut,value=value,take=value<-.1))
    return dict(execution_allowed=False,delay=delay,summary=summary(records),
                by_period=[summary([r for r in records if r['start']==t]) for t in bounds[:-1]],
                refit=fit_value([r for r in data if r['decision']+33<bounds[-1]]),records=records)
