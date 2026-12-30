"""SIM research. Price units cents. Only score after first bid above entry ask."""


def trace(books,i):
    t,b,a,s,*_=books[i]
    yield books[i]
    prev=t
    for j in range(i+1,len(books)):
        q=books[j]
        if q[0]<=prev:
            continue
        if q[3]!=s or q[0]-prev>2:
            return
        yield q
        prev=q[0]
        if prev-t>=30:
            return


def snapshot(path,r):
    # path ends exactly at the first recovery
    t,_,a,*_=path[0]
    now,b,ask,_,size,offer=path[-1]
    risk=a-r['stop']
    down=up=0
    refills=held=0
    peak=low=path[0][4]
    for x,y in zip(path,path[1:]):
        change=(y[1]-x[1])/risk
        down+=max(0,-change)
        up+=max(0,change)
        if change:
            peak=low=y[4]
        else:
            if low<=peak*.5 and y[4]>=peak*.8:
                refills+=1
                low=peak=y[4]
            peak=max(peak,y[4])
            low=min(low,y[4])
            held+=y[0]-x[0]
    elapsed=now-t
    mid=next(q for q in reversed(path) if q[0]<=t+elapsed/2)
    acceleration=(b-2*mid[1]+path[0][1])/risk/max(.1,elapsed/2)
    return dict(exhaustion=up/(up+down),refills=refills,stable=held/elapsed,
                acceleration=acceleration,delay=elapsed,progress=(b-a)/risk,
                spread=(ask-b)/risk,imbalance=(size-offer)/(size+offer),
                clearance=(r['trigger']-b)/risk,penetrated=int(b>=r['trigger']))


def study(r,books,i):
    stop=r['stop']
    a=books[i][2]
    risk=a-stop
    start=books[i][0]
    path=[]
    out=dict(hit=[None]*3,trail=None,fixed=None)
    floor=stop
    for q in trace(books,i):
        now,b,ask=q[:3]
        age=now-start
        if age<=5 and 'features' not in out:
            path.append(q)
            if b>a:
                out.update(features=snapshot(path,r),instant=b>=a+risk,at=now)
        if age<=30:
            for j in range(3):
                if b>=a+(j+1)*risk:
                    out['hit'][j]=True
        done=b<=stop or age>=30 or b>=r['target']
        if out['trail'] is None and (done or b<=floor):
            out['trail']=min(b,r['target'])-a
        if done:
            out['fixed']=min(b,r['target'])-a
            out['hit']=[bool(v) for v in out['hit']]
            break
        # Tighten only for the next bid. Never assume a fill at the stop.
        if b>=a+risk:
            floor=max(floor,a,b-max(.75*risk,2*(ask-b)))
    return out


def evaluate(rows,cut,end):
    import numpy as np
    from sklearn.linear_model import LogisticRegression,Ridge
    from sklearn.preprocessing import StandardScaler
    from sklearn.pipeline import make_pipeline
    from sklearn.metrics import roc_auc_score
    data=[r for r in rows if 'bounce' in r]
    if len({(r['cid'],r['edge']) for r in data})!=len(data):
        raise ValueError('duplicate')
    test=[r for r in data if cut<=r['decision']<end]
    def paired(items):
        x=[r['bounce'] for r in items if r['bounce']['fixed'] is not None]
        return dict(n=len(x),fixed=sum(z['fixed'] for z in x),trail=sum(z['trail'] for z in x),
                    improved=sum(z['trail']>z['fixed'] for z in x),worse=sum(z['trail']<z['fixed'] for z in x))
    def eligible(r):
        return 'features' in r['bounce'] and not r['bounce']['instant']
    train=[r['bounce'] for r in data if r['decision']+33<cut and eligible(r)]
    subset=[r for r in test if eligible(r)]
    cases=[r['bounce'] for r in subset]
    scores=[dict(symbol=r['symbol'],at=r['bounce']['at']) for r in subset]
    report=dict(execution_allowed=False,entries=len(test),instant=sum(r['bounce'].get('instant',False) for r in test),
                paired=paired(test),recovery_paired=paired(subset),scores=scores,models={})
    groups={'exhaustion':['exhaustion'],'refill':['refills','stable','imbalance'],
            'speed':['acceleration','delay','progress'],'resistance':['clearance','penetrated','spread'],
            'combined':sorted(train[0]['features'])}
    for name,keys in groups.items():
        for task in (range(4) if name=='combined' else [0]):
            net=task==3
            def label(z):
                if net:
                    return None if z['fixed'] is None else z['fixed']-1
                return z['hit'][task]
            def features(z):
                return [z['features'][k] for k in keys]
            fit=[z for z in train if label(z) is not None]
            y=np.array(list(map(label,fit)),float)
            key=name+('_net' if net else '_'+str(task+1)+'R')
            if len(y)<20 or len(set(y))<2 or not cases:
                report['models'][key]=dict(status='insufficient')
                continue
            m=make_pipeline(StandardScaler(),Ridge(alpha=50) if net else LogisticRegression(C=.08))
            m.fit(list(map(features,fit)),y)
            x=list(map(features,cases))
            p=m.predict(x) if net else m.predict_proba(x)[:,1]
            for score,v in zip(scores,p):
                score[key]=float(v)
            idx=[i for i,z in enumerate(cases) if label(z) is not None]
            actual=np.array([label(cases[i]) for i in idx],float)
            stats=dict(fit=len(y),known=len(idx),total=float(actual.sum()),base=float(y.mean()))
            if idx:
                stats.update(error=float(np.mean((p[idx]-actual)**2)),constant=float(np.mean((actual-y.mean())**2)))
                if not net and len(set(actual))==2:
                    stats['auc']=float(roc_auc_score(actual,p[idx]))
            report['models'][key]=stats
    return report


def delayed(r,books,i):
    """One share, next quote after 250 ms, original stop, target and deadline."""
    signal=r['bounce']['at']
    fill=None
    for now,b,a,*_ in trace(books,i):
        if fill is None and (b<=r["stop"] or b>=r["target"]):
            return {"state":"skip"}
        if now<signal+.25:
            continue
        if fill is None:
            if now>signal+1 or b<=r['stop'] or a>=r['target']:
                return {'state':'skip'}
            fill=a
        elif b<=r['stop'] or b>=r['target'] or now-books[i][0]>=30:
            return dict(state='resolved',gross=min(b,r['target'])-fill)
    return dict(state='unknown' if fill is not None else 'unavailable')
