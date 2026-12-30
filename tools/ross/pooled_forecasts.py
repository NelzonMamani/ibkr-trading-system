"""Shared research estimates for sparse setup families. Never authorizes execution."""
from collections import Counter
from tools.ross.continuation_lab import forecast, score, replay_path
from tools.ross.opportunity_quality import matrix, GROUPS

MODES=('price structure','price structure book trend')
FAMILIES=('MICRO','RANGE_BREAK_6','EMA9_RECLAIM','ORB_FIRST_MINUTE','THREE_BAR_RECOVERY')


def design(rows,mode):
    import numpy as np
    return np.array([v+[float(r['family']==f) for f in FAMILIES]
                     for v,r in zip(matrix(rows,mode),rows,strict=True)])


def event(r):
    return (r['cid'],r['edge'])


def weights(rows):
    counts=Counter(map(event,rows))
    return [1/counts[event(r)] for r in rows]


def fit_shared(train,mode):
    import numpy as np
    from sklearn.impute import SimpleImputer
    from sklearn.preprocessing import StandardScaler
    from sklearn.linear_model import LogisticRegression
    fits=[]
    for n in range(3):
        rows=[r for r in train if r['lab']['marks'][n] is not None]
        y=[r['lab']['marks'][n] for r in rows]
        counts=Counter(y)
        info=dict(events=len(set(map(event,rows))),hits=counts[True],known=len(rows))
        fits.append(info)
        if info['events']<40 or min(len({event(r) for r,v in zip(rows,y) if v==k}) for k in [True,False])<5:
            info.update(status='insufficient')
            continue
        w=weights(rows)
        imp=SimpleImputer(strategy='median',keep_empty_features=True,add_indicator=True)
        x=imp.fit_transform(design(rows,mode))
        sc=StandardScaler().fit(x,sample_weight=w)
        model=LogisticRegression(C=.03,max_iter=500).fit(sc.transform(x),y,sample_weight=w)
        info.update(status='shared_research',median=imp.statistics_.tolist(),
                    indicators=imp.indicator_.features_.tolist(),mean=sc.mean_.tolist(),
                    scale=sc.scale_.tolist(),weights=model.coef_[0].tolist(),bias=float(model.intercept_[0]),
                    prevalence=float(np.average(y,weights=w)))
        original=model.predict_proba(sc.transform(x))[:,1]
        if not np.allclose(original,[infer(info,v) for v in design(rows,mode)],atol=1e-12,rtol=0):
            raise ValueError('snapshot mismatch')
    return fits


def infer(fit,x):
    import numpy as np
    if fit['status']!='shared_research':
        return None
    absent=np.isnan(x)
    z=np.r_[np.where(absent,fit['median'],x),absent[fit['indicators']]]
    h=((z-fit['mean'])/fit['scale'])@fit['weights']+fit['bias']
    return float(1/(1+np.exp(-np.clip(h,-50,50))))


def fit(rows,cut,mode):
    train=[r for r in rows if r['decision']+33<cut]
    family={}
    for f in FAMILIES:
        group=[r for r in train if r['family']==f]
        heads=forecast(group,[],mode,refresh=True)
        for n,h in enumerate(heads):
            h['positives']=sum(r['lab']['marks'][n] is True for r in group)
        family[f]=heads
    return dict(execution_allowed=False,cut=cut,mode=mode,local=family,shared=fit_shared(train,mode),
                families=list(FAMILIES),schema=[GROUPS[k] for k in mode.split()])


def predict(bundle,r):
    mode=bundle['mode']
    if (r['decision']<bundle['cut'] or bundle['families']!=list(FAMILIES)
            or bundle['schema']!=[GROUPS[k] for k in mode.split()] or r['execution_allowed'] is not False):
        raise ValueError('invalid time, mode or schema')
    raw=score(bundle['local'][r['family']],r,mode)
    x=design([r],mode)[0]
    out=[]
    limit=1.
    for v,h in zip(raw,bundle['shared'],strict=True):
        source='dedicated'
        if v is None:
            v=infer(h,x)
            source='shared' if v is not None else 'abstain'
        if v is not None:
            v=min(limit,v)
            limit=v
        out.append(dict(source=source,p=v))
    return out


def audit(rows,bounds):
    rows=[r for r in rows if 'family' in r]
    if len(bounds)<2 or any(a>=b for a,b in zip(bounds,bounds[1:])):
        raise ValueError('bounds')
    if len({(r['family'],event(r)) for r in rows})!=len(rows):
        raise ValueError('duplicate')
    for r in rows:
        r['lab']=replay_path(r)
    out=dict(execution_allowed=False,windows=len(rows),events=len(set(map(event,rows))),models={},periods=[])
    for mode in MODES:
        for start,end in zip(bounds,bounds[1:]):
            bundle=fit(rows,start,mode)
            observations=[]
            for r in rows:
                if start<=r['decision']<end:
                    predictions=predict(bundle,r)
                    for n,p in enumerate(predictions):
                        h=bundle['local'][r['family']][n]
                        p['baseline']=h['positives']/h['train'] if h['train'] else bundle['shared'][n].get('prevalence')
                    observations.append(dict(family=r['family'],symbol=r['symbol'],edge=r['edge'],
                                             decision=r['decision'],observed=r['lab']['marks'],scores=predictions))
            out['periods'].append(dict(mode=mode,start=start,end=end,observations=observations))
        out['models'][mode]=fit(rows,bounds[-1],mode)
    return out


if __name__=='__main__':
    import argparse,json
    from pathlib import Path
    from tools.ross.entry_kits import replay
    cli=argparse.ArgumentParser()
    cli.add_argument('archives',nargs='+',type=Path)
    cli.add_argument('--bounds',nargs='+',type=int,required=True)
    cli.add_argument('--output',type=Path,required=True)
    args=cli.parse_args()
    result=audit(replay(args.archives,research=True),args.bounds)
    with args.output.open('x') as f:
        json.dump(result,f,allow_nan=False)
