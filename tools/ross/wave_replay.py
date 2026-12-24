"""Read-only research on paired bid paths. No broker access."""
from statistics import median
from tools.ross.bounce_study import trace, study, delayed


def observe(row,books,i=0,*,base=None):
    if base is None:
        base=study(row,books,i)
    t,_,a=books[i][:3]
    stop=row['stop']
    risk=a-stop
    result=dict(fixed=base['fixed'],tight=base['trail'],momentum=None,confirmed=None,structure=None,half=None)
    floor=structure=stop
    peak=a
    pivot=partial=None
    weak_since=None
    recent=[]
    after=[]
    wave=None
    for q in trace(books,i):
        now,b,ask,_,bs,az=q
        done=b<=stop or b>=row['target'] or now-t>=30
        gross=min(b,row['target'])-a
        for name,level in [('structure',structure),('momentum',floor)]:
            if result[name] is None and (done or b<=level):
                result[name]=gross
        # Require a sustained drawdown after a 2R run and a weakening bid.
        if result['confirmed'] is None:
            if done:
                result['confirmed']=gross
            elif peak>=a+2*risk and peak-b>=max(risk,2*(ask-b)):
                if weak_since is None:
                    weak_since=now
                elif now-weak_since>=1 and bs<az and b<=recent[0][1]:
                    result['confirmed']=gross
            else:
                weak_since=None
        if done:
            result['half']=gross if partial is None else (partial+gross)/2
            break
        if partial is None and b>=a+risk:
            partial=gross
        recent=[v for v in recent if now-v[0]<=2]+[q]
        if b<peak:
            pivot=b if pivot is None else min(pivot,b)
        if b>peak:
            if pivot is not None and pivot>a and b>=a+1.5*risk:
                structure=max(structure,pivot-1)
            peak=b
            pivot=None
        if peak>=a+2*risk:
            strong=b>=recent[0][1] and bs>=az
            noise=median([abs(x[1]-y[1]) for x,y in zip(recent,recent[1:])] or [0])
            floor=max(floor,a,peak-max((2 if strong else 1.25)*risk,3*(ask-b),3*noise))
        if 'at' not in base or now<base['at'] or wave is not None:
            continue
        after.append(q)
        if b>=a+risk:
            wave={'state':'already_1R'}
        elif now-base['at']>=1:
            if now-base['at']>1.5:
                wave={'state':'late'}
                continue
            initial=after[0][1]
            # Time weighting prevents callback bursts from dominating displayed pressure.
            pressure=sum((y[0]-x[0])*(x[4]-x[5])/(x[4]+x[5])
                         for x,y in zip(after,after[1:]))/(now-base['at'])
            speed=(initial-books[i][1])/risk/max(.1,base['at']-t)
            velocity=(b-initial)/risk/(now-base['at'])
            wave=dict(state='scored',at=now,pressure=pressure,velocity=velocity,
                      acceleration=velocity-speed,persist=b>a,second=b>initial,
                      defended=min(x[1] for x in after)>stop,
                      speed=speed,spread=(ask-b)/risk)
    if wave is None:
        wave=dict(state='ended_or_gap' if 'at' in base else 'no_observed_recovery')
    if wave['state']=='scored':
        wave['entry']=delayed(dict(row,bounce=wave),books,i)
    return dict(exits=result,wave=wave,hit=base['hit'][0])


def report(rows):
    from collections import Counter
    paired=[x['exits'] for x in rows if x['exits']['fixed'] is not None]
    outcomes={}
    for k in ('fixed','tight','momentum','structure','half','confirmed'):
        delta=[z[k]-z['fixed'] for z in paired]
        outcomes[k]=dict(gross=sum(z[k] for z in paired),better=sum(v>0 for v in delta),
                         worse=sum(v<0 for v in delta),delta=sum(delta),
                         excluding_best_delta=sum(delta)-max(delta,default=0))
    scored=[x for x in rows if x['wave']['state']=='scored']
    groups={}
    for name,rule in [('all',lambda w:True),('higher_bid',lambda w:w['second']),
                      ('positive_pressure',lambda w:w['pressure']>0),
                      ('both',lambda w:w['second'] and w['pressure']>0),
                      ('lost_recovery',lambda w:not w['persist']),
                      ('held',lambda w:w['persist']),('accelerating',lambda w:w['acceleration']>0)]:
        chosen=[x for x in scored if rule(x['wave'])]
        fills=[x['wave']['entry']['gross'] for x in chosen if 'gross' in x['wave']['entry']]
        groups[name]=dict(n=len(chosen),known=sum(x['hit'] is not None for x in chosen),
                          hits=sum(x['hit'] is True for x in chosen),resolved=len(fills),
                          gross=sum(fills) if fills else None)
    return dict(n=len(rows),paired=len(paired),exits=outcomes,groups=groups,
                states=Counter(x['wave']['state'] for x in rows))


def audit(rows,cut):
    from tools.ross.bounce_study import evaluate
    data=[r for r in rows if 'trial' in r]
    if not data or any(r.get('execution_allowed') is not False for r in data):
        raise ValueError('expected research rows')
    later=[r for r in data if r['decision']>=cut]
    groups={'all':data,'earlier':[r for r in data if r['decision']<cut],
            'later':later,'shallow':[r for r in later if r['prefix']['depth']<=.5],
            'deep':[r for r in later if r['prefix']['depth']>.5]}
    for ticker in sorted({r['symbol'] for r in later}):
        groups['without_'+ticker]=[r for r in later if r['symbol']!=ticker]
    result={name:report([r['trial'] for r in subset]) for name,subset in groups.items()}
    result.update(execution_allowed=False,cut=cut,windows=len(rows))
    if later and sum('features' in r['bounce'] and not r['bounce']['instant']
                     for r in data if r['decision']+33<cut)>=20:
        result['forecast']=evaluate(data,cut,max(r['decision'] for r in later)+1)
    return result
