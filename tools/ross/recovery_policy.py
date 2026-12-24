"""Research only. Entry forecasts are distinct from the first 1R checkpoint."""

from math import log1p
import numpy as np
from tools.ross.bounce_study import trace
from tools.ross.continuation_lab import replay_path
from tools.ross.pooled_forecasts import event,weights,FAMILIES


def checkpoint(row):
    path=row['path8']
    start,initial,ask=path[0][:3]
    risk=ask-row['stop']
    moves=[]
    previous=initial
    first=None
    for t,b,a,_,bs,az in trace(path,0):
        dt=t-start
        if b<=row['stop'] or dt>=30 or b>=row['target'] or b>=ask+3*risk:
            return None
        if b!=previous:
            moves.append((dt,(b-previous)/risk))
            previous=b
        if first is None and b>ask:
            first=dt
        if b<ask+risk:continue
        up=[x for x,d in moves if d>0]
        distinct=sum(y-x>=.2 for x,y in zip(up,up[1:]))
        early=sum(d for x,d in moves if x<=dt/2)
        late=sum(d for x,d in moves if x>dt/2)
        accel=(late-early)/max(.1,dt/2)**2
        failed=any(x>first and d<0 for x,d in moves)
        renewed=failed and moves[-1][1]>0
        return dict(at=t,sustained=bool(distinct),renewed=renewed,
                    features=[log1p(dt),log1p(dt-first),min(10,max(-10,accel)),(b-ask)/risk,
                              (a-b)/risk,(bs-az)/(bs+az),float(bool(distinct)),float(renewed),
                              sum(-d for _,d in moves if d<0),float(b>=row['trigger'])])
    return None


def manage(row,strong,extend=False):
    # Original target remains a ceiling. Simulate bids after the checkpoint.
    path=row['path8']
    start,_,ask=path[0][:3]
    risk=ask-row['stop']
    target=max(row["target"],ask+3*risk) if extend else row["target"]
    floor=row['stop']
    peak=ask
    for t,b,a,*_ in trace(path,0):
        if t-start>=30 or b<=floor or b>=target:
            return min(b,target)-ask
        peak=max(b,peak)
        if peak>=ask+2*risk:
            if extend:
                floor=max(floor,ask+risk)
                continue
            width=max((1.75 if strong else .75)*risk,2*(a-b))
            floor=max(floor,ask,peak-width)
    return None


def fit_checkpoint(train,columns=tuple(range(10))):
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler
    g=[r for r in train if r['cp'] and r['lab']['marks'][2] is not None]
    y=[r['lab']['marks'][2] for r in g]
    if len(set(map(event,g)))<25 or min(y.count(True),y.count(False))<5:return None
    x=[[r['cp']['features'][i] for i in columns] for r in g]
    w=weights(g)
    scale=StandardScaler().fit(x,sample_weight=w)
    model=LogisticRegression(C=.05,max_iter=500).fit(scale.transform(x),y,sample_weight=w)
    h=dict(columns=list(columns),mean=scale.mean_.tolist(),scale=scale.scale_.tolist(),coef=model.coef_[0].tolist(),
           bias=float(model.intercept_[0]),base=float(np.average(y,weights=w)),n=len(y))
    if not np.allclose([prob(h,r["cp"]["features"]) for r in g],model.predict_proba(scale.transform(x))[:,1],rtol=0,atol=1e-12):
        raise ValueError('snapshot')
    return h


def prob(h,x):
    return float(1/(1+np.exp(-np.clip(((np.asarray(x)[h["columns"]]-h['mean'])/h['scale'])@h['coef']+h['bias'],-50,50))))


def conversion(train):
    known=[r for r in train if r['lab']['marks'][1] and r['lab']['marks'][2] is not None]
    w=weights(known)
    prior=(1+sum(v*r['lab']['marks'][2] for r,v in zip(known,w)))/(2+sum(w))
    result={}
    for f in FAMILIES:
        y=[r['lab']['marks'][2] for r in known if r['family']==f]
        result[f]=(sum(y)+10*prior)/(len(y)+10)
    return result


def select(past,cut,f):
    g=[r for r in past if r['decision']+33<cut and r['family']==f and r['hit'] is not None]
    if len(g)<40 or sum(r['hit'] for r in g)<5:return 'original'
    return min(['original','blend','conditional'],key=lambda k:sum((r[k]-r['hit'])**2 for r in g))


def audit(rows,reference):
    data=[r for r in rows if 'family' in r]
    def key(r):return (r['family'],event(r))
    index={key(r):r for r in data}
    if len(index)!=len(data):raise ValueError('duplicate')
    for r in data:
        r['lab']=replay_path(r)
        r['cp']=checkpoint(r)
    records=[]
    for cut in sorted({v['start'] for v in reference['records']}):
        train=[r for r in data if r['decision']+33<cut]
        h=fit_checkpoint(train)
        reduced=fit_checkpoint(train,(0,3,4,5,9))
        ratios=conversion(train)
        choices={f:select(records,cut,f) for f in FAMILIES}
        for v in reference['records']:
            if v['start']!=cut:continue
            r=index[key(v)]
            if r['decision']!=v['decision'] or r['lab']['marks']!=v['marks'] or r['decision']<cut:
                raise ValueError('reference mismatch')
            _,two,three=v['forecasts']
            if three['blend'] is None or two['blend'] is None:continue
            f=r['family']
            d=dict(family=f,symbol=r['symbol'],cid=r['cid'],edge=r['edge'],decision=r['decision'],start=cut,
                   hit=v['marks'][2],original=three['p'],blend=three['blend'],conditional=two['blend']*ratios[f],
                   choice=choices[f],fixed=r['lab']['exits']['fixed'])
            d['selected']=d[d['choice']]
            d['adaptive']=d['extended']=d['fixed']
            d['defer']=False
            cp=r['cp']
            if cp and h:
                p=prob(h,cp['features'])
                if p>=h['base'] and r['target']<r['path8'][0][2]+3*(r['path8'][0][2]-r['stop']):
                    d.update(extended=manage(r,True,extend=True),defer=True)
                d.update(after=p,reduced=prob(reduced,cp["features"]),base=h['base'],sustained=cp['sustained'],renewed=cp['renewed'],
                         adaptive=manage(r,p>=h['base'] and cp['sustained']))
            records.append(d)
    end=reference['refit']['cut']
    train=[r for r in data if r['decision']+33<end]
    return dict(execution_allowed=False,records=records,cut=end,checkpoint=fit_checkpoint(train),
                conversion=conversion(train),choices={f:select(records,end,f) for f in FAMILIES})


def summarize(records):
    def error(g,keys):
        g=[r for r in g if r['hit'] is not None]
        if not g:return {}
        return dict(events=len(set(map(event,g))),**{k:float(np.average([(r[k]-r['hit'])**2 for r in g],weights=weights(g))) for k in keys})
    cp=[r for r in records if 'after' in r]
    # At most one hypothetical position per event. Stable family priority, before inspecting exits.
    chosen={}
    for r in sorted(records,key=lambda r:FAMILIES.index(r['family'])):
        chosen.setdefault(event(r),r)
    paired=[r for r in chosen.values() if None not in (r['fixed'],r['adaptive'])]
    deferred=[r for r in chosen.values() if r['defer']]
    resolved=[r for r in deferred if None not in (r['extended'],r['fixed'])]
    return dict(deferred=len(deferred),resolved=len(resolved),
                defer_fixed=sum(r['fixed']-1 for r in resolved),defer_exit=sum(r['extended']-1 for r in resolved),
                entry=error(records,['original','blend','conditional','selected']),
                checkpoint=error(cp,['after','base','reduced']),paired=len(paired),
                missing=len(chosen)-len(paired),changed=sum(r['fixed']!=r['adaptive'] for r in paired),
                fixed=sum(r['fixed']-1 for r in paired),adaptive=sum(r['adaptive']-1 for r in paired),
                groups={k:dict(n=len(g),hits=sum(bool(r['hit']) for r in g))
                        for k in ('sustained','renewed','single')
                        for g in [[r for r in cp if r['hit'] is not None and (r[k] if k!='single' else not r['sustained'])]]})
