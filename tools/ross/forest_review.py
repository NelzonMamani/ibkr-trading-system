"""Offline nonlinear challengers. Paired expanding-time evaluation only."""
import numpy as np
from tools.ross.pooled_forecasts import (FAMILIES,MODES,design,event,weights,
                                        fit,predict,replay_path)


def vector(x,med):
    missing=np.isnan(x)
    return np.concatenate((np.where(missing,med,x),missing),axis=-1).astype(np.float32)


def probability(head,v):
    if not head:
        return None
    x=vector(v,head['median'])
    total=0
    for nodes in head['trees']:
        i=0
        while nodes[i][0]>=0:
            col,threshold,left,right=nodes[i]
            i=left if float(x[col])<=threshold else right
        total+=nodes[i][1]
    return total/len(head['trees'])


def train(rows,cut,mode):
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.impute import SimpleImputer
    bundle=fit(rows,cut,mode)
    bundle['forests']=[]
    for j,h in enumerate(bundle['shared']):
        if h['status']=='insufficient':
            bundle['forests'].append(None)
            continue
        data=[r for r in rows if r['decision']+33<cut and r['lab']['marks'][j] is not None]
        y=[r['lab']['marks'][j] for r in data]
        x=design(data,mode)
        med=SimpleImputer(strategy='median',keep_empty_features=True).fit(x).statistics_
        z=vector(x,med)
        model=RandomForestClassifier(n_estimators=64,min_samples_leaf=15,max_depth=4,
                                     random_state=2400+j,n_jobs=1).fit(z,y,sample_weight=weights(data))
        head=dict(median=med.tolist(),trees=[])
        for estimator in model.estimators_:
            tree=estimator.tree_
            head['trees'].append([[int(tree.feature[i]),float(tree.threshold[i]),
                                   int(tree.children_left[i]),int(tree.children_right[i])]
                                  if tree.children_left[i]>=0 else
                                  [-1,float(tree.value[i,0,1]/sum(tree.value[i,0]))]
                                  for i in range(tree.node_count)])
        if not np.allclose([probability(head,v) for v in x],model.predict_proba(z)[:,1],rtol=0,atol=1e-12):
            raise ValueError('tree export mismatch')
        bundle['forests'].append(head)
    return bundle


def estimate(bundle,r):
    base=predict(bundle,r)
    v=design([r],bundle['mode'])[0]
    ceiling=1.
    for j,p in enumerate(base):
        tree=probability(bundle['forests'][j],v)
        if tree is not None:
            tree=ceiling=min(ceiling,tree)
        p['tree']=tree
        p['blend']=None if tree is None or p['p'] is None else (p['p']+tree)/2
    return base


def evaluate(rows,bounds,mode):
    data=[r for r in rows if 'family' in r]
    if len(bounds)<2 or any(x>=y for x,y in zip(bounds,bounds[1:])):
        raise ValueError('invalid bounds')
    if len(set((event(r),r['family']) for r in data))!=len(data):
        raise ValueError('duplicate')
    for r in data:
        r['lab']=replay_path(r)
    records=[]
    for start,end in zip(bounds,bounds[1:]):
        model=train(data,start,mode)
        for r in data:
            if start<=r['decision']<end:
                records.append(dict(cid=r['cid'],edge=r['edge'],family=r['family'],symbol=r['symbol'],
                                    start=start,decision=r['decision'],marks=r['lab']['marks'],
                                    forecasts=estimate(model,r)))
    return dict(execution_allowed=False,refit=train(data,bounds[-1],mode),records=records)


def errors(records,j):
    known=[r for r in records if r['marks'][j] is not None and r['forecasts'][j]['blend'] is not None]
    if not known:return {}
    w=weights(known)
    y=np.array([r['marks'][j] for r in known],float)
    return dict(events=len(set(map(event,known))),rows=len(known),
                **{k:float(np.average((np.array([r['forecasts'][j][k] for r in known])-y)**2,weights=w))
                   for k in ('p','tree','blend')})
