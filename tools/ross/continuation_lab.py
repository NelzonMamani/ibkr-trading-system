"""Offline research. Decision-time forecasts and separate post-entry diagnostics."""
from tools.ross.bounce_study import delayed
from statistics import median
from tools.ross.bounce_study import trace
from tools.ross.opportunity_quality import matrix


def replay_path(r):
    path=r['path8']
    t,_,a=path[0][:3]
    risk=a-r['stop']
    if t!=r['decision'] or risk<=0 or path[0][1]<=r['stop'] or r['execution_allowed'] is not False:
        raise ValueError('invalid decision')
    marks=[None]*3
    exits=dict.fromkeys(['fixed','extended','arm2','arm3','adaptive'])
    floors=dict.fromkeys(exits,r['stop'])
    peak=a
    recent=[]
    steps=[]
    wave=None
    crossed=False
    line=max(a,r['trigger'])
    for q in trace(path,0):
        now,b,ask,_,size,offer=q
        age=now-t
        if age<=30:
            for n in range(3):
                if b>=a+risk*(n+1):
                    marks[n]=True
        done=b<=r['stop'] or age>=30
        if done:
            marks=[bool(v) for v in marks]
        for key in exits:
            target=r['target'] if key=='fixed' else a+4*risk
            if exits[key] is None and (done or b<=floors[key] or b>=target):
                exits[key]=min(b,target)-a
        if done or all(v is not None for v in exits.values()):
            break
        peak=max(peak,b)
        if peak>=a+2*risk:
            floors['arm2']=max(floors['arm2'],peak-risk)
        if peak>=a+3*risk:
            floors['arm3']=max(floors['arm3'],peak-risk)
        if not recent or b!=recent[-1][1]:
            recent.append(q)
        recent=[v for v in recent if now-v[0]<=2]
        if peak>=a+2*risk:
            vol=median([abs(v[1]-u[1]) for u,v in zip(recent,recent[1:])] or [0])
            strong=len(recent)>=2 and b>recent[0][1] and size>=offer
            width=max((1.75 if strong else 1)*risk,2*(ask-b),2*vol)
            floors['adaptive']=max(floors['adaptive'],a,peak-width)
        if wave is not None:
            continue
        if marks[0]:
            wave='already_1R'
            continue
        if not steps and (age>5 or b<=a):
            continue
        if not steps or b!=steps[-1][1]:
            steps.append(q)
        if now-steps[0][0]>=1:
            if now-steps[0][0]>1.5:
                wave='late'
                continue
            changes=[(y[0],y[1]-x[1]) for x,y in zip(steps,steps[1:])]
            rises=[s for s,d in changes if d>0]
            sustained=len(rises)>=2 and rises[-1]-rises[0]>=.2 and b>steps[0][1]
            repeat=any(d<0 for _,d in changes) and b>max(z[1] for z in steps[:-1])
            crossed=any(z[1]>=line for z in steps)
            wave=dict(sustained=sustained,repeat=repeat,failed=b<=a,
                      pierced=crossed,held=crossed and b>=line,higher=b>steps[0][1],at=now)
    if isinstance(wave,dict):
        wave['delayed']=delayed(dict(r,bounce=wave),path,0)
    return dict(marks=marks,exits=exits,wave=wave)


def diagnose(rows):
    paired=[x['exits'] for x in rows if None not in x['exits'].values()]
    waves=[x for x in rows if isinstance(x['wave'],dict)]
    out=dict(n=len(rows),paired=len(paired),exits={},waves={})
    for k in ('fixed','extended','arm2','arm3','adaptive'):
        values=[x[k] for x in paired]
        out['exits'][k]=dict(gross=sum(values) if values else None,
                             without_best=sum(values)-max(values) if len(values)>1 else None)
    for key in ['all','sustained','repeat','failed','pierced','held','higher']:
        labels=[x['marks'][0] for x in waves if key=='all' or x['wave'][key]]
        fills=[x['wave']['delayed']['gross'] for x in waves if (key=='all' or x['wave'][key]) and 'gross' in x['wave']['delayed']]
        out['waves'][key]=dict(fills=len(fills),gross=sum(fills) if fills else None,n=len(labels),known=sum(v is not None for v in labels),hit=labels.count(True))
    return out


def forecast(train,test,mode,*,refresh=False):
    import numpy as np
    from sklearn.impute import SimpleImputer
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import roc_auc_score
    stats=[]
    prev=np.ones(len(test))
    for n in range(3):
        fit=[r for r in train if r['lab']['marks'][n] is not None]
        y=[r['lab']['marks'][n] for r in fit]
        idx=[i for i,r in enumerate(test) if r['lab']['marks'][n] is not None]
        z=np.array([test[i]['lab']['marks'][n] for i in idx],float)
        s=dict(train=len(y),known=len(idx),hits=int(z.sum()))
        stats.append(s)
        if (not test and not refresh) or len(y)<40 or min(y.count(True),y.count(False))<5:
            s['status']='insufficient'
            continue
        model=make_pipeline(SimpleImputer(strategy='median',keep_empty_features=True,add_indicator=True),
                            StandardScaler(),LogisticRegression(C=.03,max_iter=500))
        model.fit(matrix(fit,mode),y)
        if refresh:
            imputer,scale,reg=model[0],model[1],model[2]
            s.update(status='refit_unvalidated',median=imputer.statistics_.tolist(),
                     indicators=imputer.indicator_.features_.tolist(),mean=scale.mean_.tolist(),
                     scale=scale.scale_.tolist(),weights=reg.coef_[0].tolist(),bias=float(reg.intercept_[0]))
            continue
        prev=np.minimum(prev,model.predict_proba(matrix(test,mode))[:,1])
        s.update(base=float(np.mean(y)),predictions=prev.tolist())
        if idx:
            s.update(brier=float(np.mean((prev[idx]-z)**2)),constant=float(np.mean((np.mean(y)-z)**2)))
            if len(set(z))==2:s['auc']=float(roc_auc_score(z,prev[idx]))
    return stats


def audit(rows,bounds):
    data=[r for r in rows if 'family' in r]
    if len({(r['family'],r['cid'],r['edge']) for r in data})!=len(data):
        raise ValueError('duplicate')
    if len(bounds)<2 or any(a>=b for a,b in zip(bounds,bounds[1:])):
        raise ValueError('invalid bounds')
    for r in data:
        r['lab']=replay_path(r)
    out=dict(execution_allowed=False,families={})
    for family in sorted({r['family'] for r in data}):
        group=[r for r in data if r['family']==family]
        d=out['families'][family]=dict(all=diagnose([r['lab'] for r in group]),folds=[])
        d['refit']={mode:forecast([r for r in group if r['decision']+33<bounds[-1]],[],mode,refresh=True)
                    for mode in ('price structure','price structure book trend')}
        for start,end in zip(bounds,bounds[1:]):
            train=[r for r in group if r['decision']+33<start]
            test=[r for r in group if start<=r['decision']<end]
            d['folds'].append(dict(start=start,end=end,keys=[(r['symbol'],r['decision']) for r in test],
                results=diagnose([r['lab'] for r in test]),
                models={mode:forecast(train,test,mode) for mode in ('price structure','price structure book trend')}))
    return out


def score(snapshot,row,mode):
    import numpy as np
    x=np.asarray(matrix([row],mode)[0],float)
    output=[]
    for fit in snapshot:
        if fit.get('status')!='refit_unvalidated':
            output.append(None)
            continue
        missing=np.isnan(x)
        values=np.r_[np.where(missing,fit['median'],x),missing[fit['indicators']]]
        logit=((values-fit['mean'])/fit['scale'])@fit['weights']+fit['bias']
        p=float(1/(1+np.exp(-np.clip(logit,-50,50))))
        output.append(min([p]+[v for v in output if v is not None]))
    return output


if __name__=='__main__':
    from pathlib import Path
    import argparse,json
    from tools.ross.entry_kits import replay
    parser=argparse.ArgumentParser()
    parser.add_argument('archives',nargs='+',type=Path)
    parser.add_argument('--bounds',nargs='+',type=int,required=True)
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args()
    result=audit(list(replay(args.archives,research=True)),args.bounds)
    with args.output.open('x') as dest:
        json.dump(result,dest,allow_nan=False)
