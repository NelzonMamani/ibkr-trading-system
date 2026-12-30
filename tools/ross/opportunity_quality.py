"""Research only. Freeze the clock at the completed red pullback."""
from bisect import bisect_left
from statistics import median
from math import log1p


def context(chart,t,books,i,stop):
    at,bid,ask,source,*_=books[i]
    risk=ask-stop
    if risk<=0:
        raise ValueError("invalid entry risk")
    prev,vol,receipt=chart[t-10]
    if receipt>at or chart[t][2]>at:
        raise ValueError('future bar')
    prior=[]
    for j in range(2,32):
        bar=chart.get(t-10*j)
        if not bar or bar[2]>at:
            break
        prior.append(bar)
    o,h,l,c=prev
    f={'strength':(c-o)/risk}
    if h>l:
        f['finish']=(c-l)/(h-l)
    if len(prior)>=6:
        values=prior[:6]
        f['surge']=log1p(vol)-log1p(median(r[1] for r in values))
        f['expansion']=(h-l)/max(.01,median(r[0][1]-r[0][2] for r in values))
        f['extension']=(ask-values[-1][0][3])/risk
        highs=[x[0][1] for x in prior if x[0][1]>ask]
        f['overhead']=min(5,(min(highs)-ask)/risk) if highs else 5
        f['held']=sum(x[0][2]>=stop for x in values)/6
    # Compare displayed support in the original impulse and pullback.
    for k,start,end in [('push',t-10,t),('pause',t,t+10)]:
        q=books[bisect_left(books,(start,)):bisect_left(books,(end,))]
        if len(q)<3 or q[0][0]-start>2 or end-q[-1][0]>2 or any(v[3]!=source for v in q):
            continue
        if any(y[0]-x[0]>2 for x,y in zip(q,q[1:])):
            continue
        f[k+'_pressure']=median((v[4]-v[5])/(v[4]+v[5]) for v in q)
        f[k+'_rise']=(q[-1][1]-q[0][1])/risk
        f[k+'_spread']=median(v[2]-v[1] for v in q)/risk
    return f


GROUPS={
    'price':'spread risk distance latency',
    'structure':'recovery depth impulse volume strength finish surge expansion extension overhead held',
    'book':'queue bid_change tightening queue_change bounce activity push_pressure pause_pressure push_rise pause_rise push_spread pause_spread',
    'trend':'trend6 trend30'
}
MODES=('price','structure','book','price structure','structure book','price structure book trend')


def matrix(rows,mode):
    """Whitelist decision-time quantities. Labels never enter training features."""
    names=[v for group in mode.split() for v in GROUPS[group].split()]
    return [[d.get(v,float('nan')) for v in names]
            for r in rows for d in [{**r['prefix'],**r['quality_context']}]]


def predict(train,test,mode):
    import numpy as np
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression, Ridge
    measured=[r for r in train if 'gross' in r['arms']['A']]
    x=matrix(measured,mode)
    z=matrix(test,mode)
    arms=[r['arms']['A'] for r in measured]
    win=[a['gross']>0 for a in arms]
    failure=[a['state']=='STOP' and a['seconds']<=5 for a in arms]
    target=[(a['gross']-1)/(a['ask']-r['stop']) for a,r in zip(arms,measured)]
    if len(measured)<40 or min(len(set(win)),len(set(failure)))<2:
        raise ValueError('insufficient resolved outcomes')
    def estimate(y,reg=False):
        m=make_pipeline(SimpleImputer(strategy='median',add_indicator=True,keep_empty_features=True),
                        StandardScaler(),Ridge(alpha=100) if reg else LogisticRegression(C=.03,max_iter=500))
        m.fit(x,y)
        return m.predict(z) if reg else m.predict_proba(z)[:,1]
    p=estimate(win)
    loss=estimate(failure)
    net=estimate(target,True)
    return [dict(win=float(w),failure=float(l),net_r=float(n),
                 quality=bool(w>np.mean(win) and l<np.mean(failure)),
                 positive=bool(w>np.mean(win) and l<np.mean(failure) and n>0))
            for w,l,n in zip(p,loss,net)]


def summary(rows):
    import collections
    known=[x for x in rows if 'gross' in x['arms']['A']]
    arms=[x['arms']['A'] for x in known]
    gross=[a['gross'] for a in arms]
    symbols=collections.Counter()
    for x,v in zip(known,gross):
        symbols[x['symbol']]+=v
    return dict(selected=len(rows),n=len(known),symbols=len(symbols),wins=sum(v>0 for v in gross),
                quick_stop=sum(a['state']=='STOP' and a['seconds']<=5 for a in arms),
                gross=sum(gross) if gross else None,
                net=sum(gross)-len(gross) if gross else None,
                mean=sum(gross)/len(gross) if gross else None,
                without_best=sum(gross)-max(gross) if len(gross)>1 else None,
                without_best_symbol=sum(gross)-max(symbols.values()) if len(symbols)>1 else None)


def unseen(train,test,mode):
    predictions=[None]*len(test)
    for symbol in sorted({r['symbol'] for r in test}):
        indices=[i for i,r in enumerate(test) if r['symbol']==symbol]
        fitted=predict([r for r in train if r['symbol']!=symbol],
                       [test[i] for i in indices],mode)
        for i,prediction in zip(indices,fitted):
            predictions[i]=prediction
    return predictions


def walk(rows,bounds,exclude_symbol=False):
    data=[r for r in rows if 'quality_context' in r]
    if len({(r['cid'],r['edge']) for r in data})!=len(data):
        raise ValueError('duplicate candidate')
    if any(a>=b for a,b in zip(bounds,bounds[1:])):
        raise ValueError('unordered split')
    totals={};periods=[]
    for start,end in zip(bounds,bounds[1:]):
        train=[r for r in data if r['decision']+33<start]
        test=[r for r in data if start<=r['decision']<end]
        if not test:continue
        sets={'all':test}
        for mode in MODES:
            pred=(unseen if exclude_symbol else predict)(train,test,mode)
            for rule in ('quality','positive'):
                sets[mode+'/'+rule]=[r for r,p in zip(test,pred) if p[rule]]
        for k,v in sets.items():
            totals.setdefault(k,[]).extend(v)
        periods.append(dict(start=start,train=len(train),results={k:summary(v) for k,v in sets.items()}))
    return dict(execution_allowed=False,exclude_symbol=exclude_symbol,periods=periods,overall={k:summary(v) for k,v in totals.items()})


if __name__=='__main__':
    import argparse,json
    from datetime import datetime
    parser=argparse.ArgumentParser()
    parser.add_argument('file')
    parser.add_argument('boundaries',nargs='+',type=datetime.fromisoformat)
    parser.add_argument('--exclude-symbol', action='store_true')
    args=parser.parse_args()
    if len(args.boundaries)<2 or any(t.utcoffset() is None for t in args.boundaries):
        parser.error('supply at least two timezone-aware boundaries')
    with open(args.file) as source:
        print(json.dumps(walk(list(map(json.loads,source)),[t.timestamp() for t in args.boundaries],args.exclude_symbol),allow_nan=False))
