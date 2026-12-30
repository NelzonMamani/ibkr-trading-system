"""Offline labels only. Never expose future bid paths to entry features."""
from tools.ross.opportunity_quality import matrix


def labels(books,i,stop):
    start,bid,ask,stream,*_=books[i]
    result=dict(rebound=None,defence=None,room=None)
    previous=start
    for j in range(i+1,len(books)):
        now,b,_,source,*_=books[j]
        if now<=previous:
            continue
        if source!=stream or now-previous>2:
            break
        previous=now
        age=now-start
        if age>5:
            result['defence']=True
            result['rebound']=bool(result['rebound'])
        if age>30:
            result['room']=bool(result['room'])
            break
        if b<=stop:
            return {k:bool(v) for k,v in result.items()}
        if age<=5 and b>ask:
            result['rebound']=True
        if b>=ask+(ask-stop):
            result['room']=True
        if result['room'] and age>5:
            break
    return result


def targets(row):
    arm=row['arms']['A']
    return dict(row['future_labels'],continuation=row['break_before_stop'],
                net=arm['gross']-1 if 'gross' in arm else None)


def evaluate(rows,start,end):
    """Frozen chronological evaluation with 33 seconds for label maturity."""
    import numpy as np
    from sklearn.impute import SimpleImputer
    from sklearn.preprocessing import StandardScaler
    from sklearn.pipeline import make_pipeline
    from sklearn.linear_model import LogisticRegression,Ridge
    from tools.ross.opportunity_quality import summary,predict
    data=[r for r in rows if 'quality_context' in r]
    if len(set((r['cid'],r['edge']) for r in data))!=len(data):
        raise ValueError('duplicate opportunity')
    train=[r for r in data if r['decision']+33<start]
    test=[r for r in data if start<=r['decision']<end]
    mode='price structure'
    base=predict(train,test,mode)
    scores=[dict(symbol=r['symbol'],decision=r['decision'],quality=p['quality'])
            for r,p in zip(test,base)]
    report={}
    for name in ('continuation','rebound','defence','room','net'):
        use=[r for r in train if targets(r)[name] is not None]
        y=np.array([targets(r)[name] for r in use],float)
        if len(use)<40 or len(set(y))<2:
            raise ValueError('insufficient labels for '+name)
        net=name=='net'
        model=make_pipeline(SimpleImputer(strategy='median',add_indicator=True,keep_empty_features=True),
                            StandardScaler(),Ridge(alpha=100) if net else LogisticRegression(C=.03,max_iter=500))
        features=mode+(' book' if name in ('defence','rebound') else '')
        model.fit(matrix(use,features),y)
        x=matrix(test,features)
        p=model.predict(x) if net else model.predict_proba(x)[:,1]
        for row,value in zip(scores,p):
            row[name]=float(value)
        idx=[i for i,r in enumerate(test) if targets(r)[name] is not None]
        actual=np.array([targets(test[i])[name] for i in idx],float)
        metrics=dict(train=len(use),known=len(idx),baseline=float(y.mean()),forecast=float(p.mean()))
        if idx:
            metrics.update(observed=float(actual.mean()),mse=float(np.mean((actual-p[idx])**2)),
                           constant_mse=float(np.mean((actual-y.mean())**2)))
        report[name]=metrics
    for row in scores:
        row['decision_label']='REJECT' if row['net']<=0 else 'WAIT'
        if row['net']>0 and row['quality'] and all(row[k]>report[k]['baseline'] for k in report if k!='net'):
            row['decision_label']='ENTER_SIM'
    return dict(execution_allowed=False,metrics=report,scores=scores,all=summary(test),
                quality=summary([r for r,p in zip(test,base) if p['quality']]),
                groups={g:summary([r for r,s in zip(test,scores) if s['decision_label']==g])
                        for g in ['ENTER_SIM','WAIT','REJECT']})
