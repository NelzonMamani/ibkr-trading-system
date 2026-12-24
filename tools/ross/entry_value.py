"""Cross-fit a net entry filter. All signals are observed before the exit path."""
from tools.ross.opportunity_quality import matrix
from tools.ross.pooled_forecasts import FAMILIES, event, weights
from tools.ross.continuation_lab import replay_path
from tools.ross.experiment_suite import stats


def audit(rows,bounds):
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import Ridge
    from sklearn.preprocessing import StandardScaler
    mode='price structure book trend'
    data=[r for r in rows if 'family' in r]
    outcomes={id(r):replay_path(r)['exits']['fixed'] for r in data}
    unique={}
    for r in sorted(data,key=lambda x:FAMILIES.index(x['family'])):
        unique.setdefault(event(r),r)

    def design(group):
        return [v+[float(r['family']==f) for f in FAMILIES]
                for v,r in zip(matrix(group,mode),group,strict=True)]

    decisions=[]
    for cut,end in zip(bounds,bounds[1:]):
        train=[r for r in data if r['decision']+33<cut and outcomes[id(r)] is not None]
        test=[r for r in unique.values() if cut<=r['decision']<end]
        if not test or len(set(map(event,train)))<40:
            continue
        w=weights(train)
        imp=SimpleImputer(strategy='median',add_indicator=True,keep_empty_features=True)
        x=imp.fit_transform(design(train))
        scale=StandardScaler().fit(x,sample_weight=w)
        reg=Ridge(alpha=150).fit(scale.transform(x),[outcomes[id(r)]-1 for r in train],sample_weight=w)
        estimates=reg.predict(scale.transform(imp.transform(design(test))))
        for r,v in zip(test,estimates,strict=True):
            decisions.append(dict(symbol=r['symbol'],edge=r['edge'],family=r['family'],start=cut,
                                  estimate=float(v),gross=outcomes[id(r)]))
    def report(group):
        return {k:stats([(r['symbol'],r['gross']) for r in group if k=='all' or r['estimate']>0])
                for k in ('all','positive')}
    return dict(execution_allowed=False,summary=report(decisions),records=decisions,
                families={f:report([r for r in decisions if r['family']==f]) for f in FAMILIES},
                periods=[report([r for r in decisions if r['start']==t]) for t in bounds[:-1]])
