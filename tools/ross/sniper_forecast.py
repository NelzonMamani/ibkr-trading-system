"""Offline prediction inputs frozen at the first eligible paired ask."""
from bisect import bisect_left
from math import log1p


def features(chart,t,books,i,stop,trigger):
    (o,h,l,c),v,seen=chart[t]
    (po,ph,pl,pc),pv,_=chart[t-10]
    at,b,a,source,bs,az=books[i]
    risk=a-stop
    f=dict(spread=(a-b)/risk, risk=log1p(risk), distance=(trigger-a)/risk,
           latency=at-t-10, queue=(bs-az)/(bs+az), recovery=(c-l)/(h-l),
           volume=log1p(v)-log1p(pv), drift=(b-c)/risk)
    if ph>pl:
        f.update(depth=(ph-l)/(ph-pl), impulse=(pc-po)/(ph-pl))
    # A prefix only. Reset on a change in the quote subscription.
    history=[]
    for j in range(i-1,-1,-1):
        stamp,bid,ask,stream,size,offer=books[j]
        if at-stamp>3 or stream!=source:
            break
        if stamp<at:
            history.append((stamp,bid,ask,size,offer))
    if history and at-history[-1][0]>=1:
        _,old,offer,size,sell=history[-1]
        f.update(bid_change=(b-old)/risk, tightening=(offer-old-a+b)/risk,
                 queue_change=f["queue"]-(size-sell)/(size+sell),
                 bounce=(b-min([b]+[r[1] for r in history]))/risk,
                 activity=log1p(len(history)))
    for n in (6,30):
        prefix=[chart.get(t-10*k) for k in range(n)]
        if all(x and x[2]<=seen for x in prefix):
            f["trend"+str(n)]=(c-prefix[-1][0][0])/risk
    return f


def barrier(books,i,stop,trigger,end):
    """A new bid at the conventional trigger before stop during candle three."""
    at,_,_,source,*_=books[i]
    for j in range(i+1,len(books)):
        now,b,_,stream,*_=books[j]
        if now<=at:
            continue
        if source!=stream or now-at>2:
            return None
        if now>=end:
            return False
        if b<=stop:
            return False
        if b>=trigger:
            return True
        at=now
    return None


GROUPS = {
    "cost": "spread risk distance latency",
    "shape": "recovery depth impulse volume",
    "flow": "queue bid_change tightening queue_change bounce activity",
    "trend": "trend6 trend30",
}
COMBINATIONS = ["cost","shape","flow","trend","cost shape","cost flow",
                "shape flow","shape trend","flow trend","cost shape flow",
                "cost shape flow trend"]


def evaluate(rows, day, *, cutoff=None, end=None):
    """Fit on previous dates only. No exit data, realised crossing or ticker in X."""
    import numpy as np
    from datetime import datetime, timezone
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from sklearn.metrics import roc_auc_score
    from sklearn.ensemble import RandomForestClassifier
    def date(r):
        return datetime.fromtimestamp(r['edge'],timezone.utc).date().isoformat()
    data=[x for x in rows if 'prefix' in x and date(x)<=day]
    if len({(x['cid'],x['edge']) for x in data})!=len(data):
        raise ValueError('duplicate contract and clock')
    start=cutoff if cutoff is not None else datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()
    train=[x for x in data if x["decision"]+33<start]
    test=[x for x in data if start<=x["decision"]<(end if end is not None else start+86400)]
    if not train or not test:
        raise ValueError('need earlier and later sessions')
    out={}
    for objective in ('break','profit'):
        def label(r):
            if objective=='break':
                return r['break_before_stop']
            gross=r['arms']['A'].get('gross')
            return None if gross is None else gross>0
        fit=[x for x in train if label(x)!=None]
        y=np.array([label(x) for x in fit],dtype=int)
        if len(set(y))<2:
            raise ValueError('both outcomes needed')
        valid=np.array([label(x)!=None for x in test])
        actual=np.array([int(label(x)) for x in test if label(x)!=None])
        scores={}
        for name in ['constant',*COMBINATIONS,'forest']:
            groups=COMBINATIONS[-1] if name=='forest' else name
            if name=='constant':
                probs=np.full(len(test),y.mean())
            else:
                keys=[key for group in groups.split() for key in GROUPS[group].split()]
                def matrix(rs):
                    return [[r['prefix'].get(k,np.nan) for k in keys] for r in rs]
                model=make_pipeline(SimpleImputer(strategy='median',add_indicator=True),StandardScaler(),
                    RandomForestClassifier(n_estimators=150,min_samples_leaf=15,max_depth=4,random_state=42)
                    if name=='forest' else LogisticRegression(C=.1,max_iter=500))
                model.fit(matrix(fit),y)
                probs=model.predict_proba(matrix(test))[:,1]
            keep=[r for r,p in zip(test,probs) if p>y.mean()+.05]
            marks=[r['arms']['A']['gross'] for r in keep if 'gross' in r['arms']['A']]
            calls=[label(r) for r in keep if label(r)!=None]
            scores[name]=dict(brier=float(np.mean((probs[valid]-actual)**2)) if len(actual) else None,
                auc=float(roc_auc_score(actual,probs[valid])) if len(set(actual))>1 else None,
                selected=len(keep),known=len(calls),success=sum(calls),
                measured=len(marks),gross=sum(marks) if marks else None,
                without_best=sum(marks)-max(marks) if len(marks)>1 else None,
                after_cent=sum(marks)-len(marks) if marks else None,
                contributions={s:sum(x["arms"]["A"].get("gross",0) for x in keep if x["symbol"]==s)
                               for s in sorted({r["symbol"] for r in keep if "gross" in r["arms"]["A"]})},
                wins=sum(v>0 for v in marks),symbols=len({r['symbol'] for r in keep}))
        out[objective]=dict(train=len(y),base=float(y.mean()),test=len(test),known=len(actual),
                            successes=int(actual.sum()),scores=scores)
    return out


if __name__=='__main__':
    import argparse,json
    parser=argparse.ArgumentParser()
    parser.add_argument("file")
    parser.add_argument("--day",required=True)
    args=parser.parse_args()
    with open(args.file) as source:
        print(json.dumps(evaluate(map(json.loads,source),args.day),allow_nan=False))
