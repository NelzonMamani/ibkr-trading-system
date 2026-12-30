"""Time-locked offline MP03–05 studies. Use received evidence only."""
from bisect import bisect_left
from collections import defaultdict
from math import ceil, floor
from datetime import datetime,timezone


from tools.ross.entry_kits import outcome, opportunity, stamp, _valid
from tools.ross.sniper_forecast import barrier


def refill(path):
    """Displayed size falls and then recovers at an unchanged bid. No inferred fills."""
    high=trough=None
    count=0
    for at,bid,ask,stream,size,offer in path:
        if high is None or bid!=price or stream!=source or at-last>1:
            high=trough=size
            count=0
        elif at>last:
            high=max(high,size)
            trough=min(trough,size)
            if trough<=high*.7 and size>=high*.9:
                count+=1
                high=trough=size
        price,source,last=bid,stream,at
    return count


def context(chart,t):
    prefix=[]
    for n in range(1,61):
        r=chart.get(t-10*n)
        if not r or r[2]>t+7:
            break
        prefix.append(r)
    if len(prefix)<9:
        return None,None,None
    closes=[r[0][3] for r in reversed(prefix)]
    ema=closes[0]
    for value in closes[1:]:
        ema=.8*ema+.2*value
    total=sum(r[1] for r in prefix)
    weighted=sum(r[1]*sum(r[0][1:])/3 for r in prefix)/total
    travel=sum(abs(x-y) for x,y in zip(closes[-7:],closes[-6:]))
    slope=(closes[-1]-closes[-7])/travel if travel else 0
    return ema,weighted,('UP' if slope>.35 else 'DOWN' if slope<-.35 else 'RANGE')


def snapshot(chart,t,half,books,tape,sec):
    """t is the start of the developing second candle. Never access its final OHLC."""
    assert sec in (7,8,9)
    now=t+sec
    (po,ph,pl,pc),pv,received=chart[t-10]
    (o,h,l,c),v,seen=half
    if not (po<pc and received<=seen<=now and v>0):
        return None
    i=bisect_left(books,(now,))
    if not i or now-books[i-1][0]>1:
        return None
    history=books[bisect_left(books,(now-3,)):i]
    last,b,a,source,size,offer=history[-1]
    if any(x[3]!=source for x in history):
        return None
    prints=tape[bisect_left(tape,(t+5,)):bisect_left(tape,(now,))]
    prints=[x for x in prints if x[2]>=t+5 and x[3]==source[0]]
    if not prints or now-prints[-1][0]>1:
        return None
    prices=[round(x[1],6) for x in prints]
    close=prices[-1]
    low=min(l,min(prices))
    high=max(h,max(prices))
    if not (close<o and low>pl and close>=po):
        return None
    stop=ceil(low)-1
    trigger=floor(high)+1
    if stop<=0 or not stop<b<=a<trigger:
        return None
    ema,weighted,regime=context(chart,t)
    tolerance=max(1,(ph-pl)*.15)
    supports=sum(abs(low-x)<=tolerance for x in (po,ema,weighted) if x is not None)
    speed1=(c-o)/5
    speed2=(close-c)/(sec-5)
    # Compare consecutive speeds from the developing pullback itself.
    mid=now-1
    preceding=[x for x in prints if x[0]<mid]
    accelerating=None
    if preceding:
        reference=round(preceding[-1][1],6)
        slope=(reference-c)/(sec-6)
        accelerating=close>reference and close-reference>slope
    decel=speed1<0 and speed2>speed1
    exhaustion=decel and close>low and b>=c and v*2<pv
    depth=(ph-low)/(ph-pl)
    quality=0<=depth<=.5 and v*2<pv
    return dict(sec=sec,stop=stop,trigger=trigger,source=source,
                recovery=(close-low)/(high-low),decel=decel,exhaustion=exhaustion,
                refill=refill(history)>0,quality=quality,acceleration=speed2-speed1,
                accelerating=accelerating,support=supports>=2 if ema is not None else None,regime=regime,
                pressure=size>offer,spread=(a-b)/(a-stop),depth=depth,
                setup='SHALLOW' if 0<=depth<=.5 else 'DEEP')


def simulate(chart,t,half,books,tape,sec):
    f=snapshot(chart,t,half,books,tape,sec)
    if not f:
        return
    i=bisect_left(books,(t+sec,))
    if i==len(books):
        return
    at,b,a,source,*_=books[i]
    if at>=t+sec+1 or source!=f['source'] or not f['stop']<b<=a<f['trigger']:
        return
    target=f['trigger']+2*(f['trigger']-f['stop'])
    result=outcome(books,i,f['stop'],target,f['trigger'],'fixed')
    return dict(features=f,at=at,ask=a,bid=b,trial=result,
                breakout=barrier(books,i,f['stop'],f['trigger'],t+20))


def trials(records,epoch,quotes,tape,charts):
    first=defaultdict(dict)
    for r in records:
        t=int(r['start'])
        if t%10 or r['connection_epoch']!=epoch or r['execution_allowed'] is not False:
            continue
        ohlc=tuple(map(float,r['ohlc']))
        v=float(r['volume'])
        seen=stamp(r['received_utc'])
        if seen<t+5 or not _valid(ohlc,v) or not v:
            continue
        key=(r['symbol'],r['con_id'],r['request_id'])
        first[key].setdefault(t,(tuple(round(z*100,6) for z in ohlc),v,seen))
    done=set()
    for key,chart in charts:
        name=key[:2]
        for t,half in sorted(first[key].items()):
            if (name,t) in done or t-10 not in chart:
                continue
            q,s=quotes[name],tape[name]
            arms={}
            for sec in (7,8,9):
                res=simulate(chart,t,half,q,s,sec)
                if res:arms[str(sec)]=res
            if not arms:continue
            done.add((name,t))
            control=opportunity(chart,t,q,s) if t in chart else None
            yield dict(symbol=name[0],cid=name[1],epoch=epoch,t=t,arms=arms,
                       controls=control['arms'] if control else {},execution_allowed=False)


def filters(f):
    return {'all':True,'decel':f['decel'],'exhaustion':f['exhaustion'],
            'refill':f['refill'],'quality':f['quality'],'support':bool(f['support']),
            'recovery':f['recovery']>=.5,'acceleration':f['accelerating'] is True,
            'uptrend':f['regime']=='UP','refill_exhaust':f['refill'] and f['exhaustion'],
            'quiet_defended':f['quality'] and f['refill'] and f['pressure'],
            'confluence':bool(f['support']) and f['decel'] and f['spread']<=.5}


def vector(f):
    return [float(f[k]) for k in ('sec','depth','recovery','spread','pressure',
             'acceleration','decel','exhaustion','refill','quality')] + [
             int(f['accelerating'] is True),int(f['accelerating'] is None),int(f['support'] is True),int(f['support'] is None),
             int(f['regime']=='UP'),int(f['regime']=='DOWN'),int(f['regime'] is None)]


def model(train, objective, setup=None):
    """Use one total unit of training weight per opportunity across timings."""
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    X,y,weights=[],[],[]
    for r in train:
        cases=[]
        for item in r['arms'].values():
            f=item['features']
            if setup and f['setup']!=setup:
                continue
            value=item['breakout'] if objective=='breakout' else item['trial'].get('gross')
            if value is not None:
                cases.append((vector(f),int(value>0)))
        for x,label in cases:
            X.append(x)
            y.append(label)
            weights.append(1/len(cases))
    if sum(weights)<30 or len(set(y))<2:
        return None
    predictor=make_pipeline(StandardScaler(), LogisticRegression(C=.1,max_iter=500))
    predictor.fit(X,y,logisticregression__sample_weight=weights)
    base=sum(v*w for v,w in zip(y,weights))/sum(weights)
    return predictor,base


def choose_kit(train, minimum=20):
    """Prior-session selection by regime. Use first signal, charge 1 cent, allow abstention."""
    groups=defaultdict(lambda:defaultdict(list))
    for r in train:
        taken=set()
        for clock in ("7","8","9"):
            item=r["arms"].get(clock)
            if not item:
                continue
            f=item["features"]
            for name,active in filters(f).items():
                if active and name not in taken:
                    taken.add(name)
                    groups[f["regime"] or "UNKNOWN"][name].append(item["trial"].get("gross"))
    pick={}
    for regime,arms in groups.items():
        best=0
        pick[regime]="SKIP"
        for name,marks in arms.items():
            actual=[v-1 for v in marks if v is not None]
            if len(actual)<minimum or len(actual)<.7*len(marks):
                continue
            robust=(sum(actual)-max(actual))/len(marks)
            if robust>best:
                best=robust
                pick[regime]=name
    return pick


def score(rows,day):
    """Chronological, irrevocable first eligible clock per configuration."""
    start=datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()
    if len(set((r['cid'],r['t']) for r in rows))!=len(rows):
        raise ValueError('duplicate opportunity')
    train=[r for r in rows if r['t']+43<start]
    test=[r for r in rows if start<=r['t']<start+86400]
    if not train or not test:
        raise ValueError('need prior and evaluation sessions')
    models={(obj,k):model(train,obj,k) for obj in ('profit','breakout') for k in (None,'SHALLOW','DEEP')}
    picks=choose_kit(train)
    selected=defaultdict(list)
    forecasts=defaultdict(list)
    for r in test:
        chosen={}
        for clock in ('7','8','9'):
            item=r['arms'].get(clock)
            if not item:continue
            f=item['features']
            options=filters(f)
            options["auto"]=options.get(picks.get(f["regime"] or "UNKNOWN","SKIP"),False)
            options['clock_'+clock]=True
            for obj in ('profit','breakout'):
                for kind in (None,f['setup']):
                    pack=models[obj,kind]
                    if not pack:continue
                    estimator,base=pack
                    prob=float(estimator.predict_proba([vector(f)])[0,1])
                    name=obj+('_specific' if kind else '_pooled')
                    options[name]=prob>base+.05
                    label=item['trial'].get('gross') if obj=='profit' else item['breakout']
                    if label is not None:
                        forecasts[name,clock].append(((prob-int(label>0))**2,(base-int(label>0))**2))
            for name,active in options.items():
                selected[name]
                if active and name not in chosen:
                    chosen[name]=item
        for name,item in chosen.items():
            selected[name].append(item)
    def summary(items):
        marks=[i['trial']['gross'] for i in items if 'gross' in i['trial']]
        return dict(attempts=len(items),measured=len(marks),wins=sum(v>0 for v in marks),
                    gross=sum(marks) if marks else None,
                    minus_best=sum(marks)-max(marks) if len(marks)>1 else None)
    return dict(train=len(train),test=len(test),execution_allowed=False,selector=picks,
                trials={k:summary(v) for k,v in selected.items()},
                brier={name+'_'+clock:[sum(x)/len(x) for x in zip(*v)]
                       for (name,clock),v in forecasts.items()})


if __name__=='__main__':
    import argparse,json
    parser=argparse.ArgumentParser()
    parser.add_argument('rows')
    parser.add_argument('--day',required=True)
    args=parser.parse_args()
    with open(args.rows) as source:
        print(json.dumps(score(list(map(json.loads,source)),args.day),allow_nan=False))
