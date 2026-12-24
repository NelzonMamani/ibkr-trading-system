"""One-command, read-only comparison. All prices and per-share P&L are cents."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from math import isfinite
import json


def stats(attempts):
    """Keep unresolved observations visible. Do not mark missing exits at zero."""
    known = [(ticker, value) for ticker, value in attempts if value is not None]
    result = dict(attempts=len(attempts), known=len(known), missing=len(attempts)-len(known))
    if not known:
        return result
    by_symbol = Counter()
    net = []
    for ticker, gross in known:
        if not isfinite(gross):
            raise ValueError('nonfinite return')
        net.append(gross - 1)
        by_symbol[ticker] += gross - 1
    result.update(symbols=len(by_symbol), gross=sum(net)+len(net), net=sum(net),
                  wins=sum(v>0 for v in net), stress=sum(net)-len(net),
                  without_best=sum(net)-max(net) if len(net)>1 else None,
                  without_best_ticker=sum(net)-max(by_symbol.values()) if len(by_symbol)>1 else None)
    return result


def delayed(row, delay):
    """Retain absolute stop, target and deadline. No retry after a skipped quote."""
    from tools.ross.bounce_study import trace
    path = row['path8']
    t, _, initial = path[0][:3]
    fill = None
    for now,bid,ask,*_ in trace(path,0):
        if fill is None:
            if bid<=row['stop'] or bid>=row['target']:
                return 'invalidated',None
            if now-t<delay:
                continue
            if now-t>delay+1:
                return 'late',None
            if ask>=row['target'] or ask-initial>(initial-row['stop'])*.25:
                return 'chase',None
            fill=ask
        elif bid<=row['stop'] or bid>=row['target'] or now-t>=30:
            return 'resolved',min(bid,row['target'])-fill
    return ('missing_exit' if fill is not None else 'missing_entry'),None


def ledger(rows):
    """Return independent cohorts plus like-for-like exit comparisons."""
    from tools.ross.continuation_lab import replay_path
    from tools.ross.sniper_clock import filters
    totals=defaultdict(list)
    pairs=defaultdict(list)
    statuses=defaultdict(Counter)
    for r in rows:
        if r.get('execution_allowed') is not False:
            raise ValueError('only research records are accepted')
        symbol=r['symbol']

        def add(key,value):
            totals[key].append((symbol,value))

        def pair(key,first,second):
            pairs[key].append((symbol,first,second))

        arms=r.get('arms',{})
        if r.get('clock_trial'):
            for sec,arm in arms.items():
                val=arm['trial'].get('gross')
                add('clock/'+sec,val)
                for name,yes in filters(arm['features']).items():
                    if yes:
                        add('clock/'+sec+'/'+name,val)
                if 'A' in r['controls']:
                    pair('clock_'+sec+'_vs_red_close',r['controls']['A'].get('gross'),val)
            continue
        for key,arm in arms.items():
            add('entry/'+key,arm.get('gross'))
            statuses['entry/'+key][arm['state']]+=1
        if 'ROSS' in arms:
            for key in ('A','D','E','C','E_TREND'):
                if key in arms:
                    pair(key+'_vs_ROSS',arms['ROSS'].get('gross'),arms[key].get('gross'))
        if 'family' not in r:
            continue
        family=r['family']
        trial=replay_path(r)
        fixed=trial['exits']['fixed']
        for key,value in trial['exits'].items():
            name=family+'/exit/'+key
            add(name,value)
            if key!='fixed':
                pair(name,fixed,value)
        wave=trial['wave']
        if isinstance(wave,dict):
            for condition in ('sustained','repeat','higher','held','failed'):
                if wave[condition]:
                    add(family+'/wave/'+condition,wave['delayed'].get('gross'))
        if 'trial' in r:
            if fixed!=arms['A'].get('gross'):
                raise ValueError('inconsistent baseline exit')
            for key,value in r['trial']['exits'].items():
                pair('MICRO/protection/'+key,fixed,value)
        for delay in (.25,.5):
            key=family+'/latency/'+str(delay)
            state,value=delayed(r,delay)
            statuses[key][state]+=1
            if state in ('resolved','missing_exit'):
                add(key,value)
                pair(key,fixed,value)
    matched={}
    for key,items in pairs.items():
        known=[(s,a,b) for s,a,b in items if None not in (a,b)]
        matched[key]=dict(attempts=len(items),matched=len(known),
                          baseline=stats([(s,a) for s,a,b in known]),
                          alternative=stats([(s,b) for s,a,b in known]),
                          improved=sum(b>a for s,a,b in known),worse=sum(b<a for s,a,b in known))
    return dict(cohorts={k:stats(v) for k,v in totals.items()},paired=matched,statuses=statuses)


def run(rows,archives,bounds):
    from tools.ross import (forest_review, recovery_policy, five_questions,
                            sniper_forecast, sniper_clock, opportunity_quality, bounce_study)
    if len(bounds)<2 or any(a>=b for a,b in zip(bounds,bounds[1:])):
        raise ValueError('at least two increasing UTC boundaries required')
    clocks=[r for r in rows if r.get('clock_trial')]
    core=[r for r in rows if not r.get('clock_trial')]
    micro=[r for r in core if r.get('family')=='MICRO']
    report=dict(execution_allowed=False,archives=len(archives),
                detailed=sum(a['detailed'] for a in archives),bounds=bounds,
                families=Counter(r['family'] for r in core if 'family' in r),
                clock_windows=len(clocks),comparison=ledger(rows),models={})
    from tools.ross.exit_matrix import compare, matched_horizons
    report['shadow_exits']=compare(core)
    report["matched_horizons"]=matched_horizons(core)
    snapshots={}
    from tools.ross import hold_value, entry_value
    for delay in (.25,.5,1):
        trial=hold_value.audit(core,bounds,delay)
        snapshots[str(delay)]=trial
        report["hold_"+str(delay)]=trial["summary"]
    snapshots["entry_value"]=entry_value.audit(core,bounds)
    report["entry_value"]=snapshots["entry_value"]["summary"]
    for mode in forest_review.MODES:
        reference=forest_review.evaluate(core,bounds,mode)
        policy=recovery_policy.audit(core,reference)
        snapshots[mode]=dict(forecast=reference,recovery=policy)
        report['models'][mode]=dict(
            errors=[forest_review.errors(reference['records'],i) for i in range(3)],
            management=recovery_policy.summarize(policy['records']),
            by_family={f:recovery_policy.summarize([x for x in policy['records'] if x['family']==f])
                       for f in forest_review.FAMILIES})
    start,end=bounds[-2:]
    day=datetime.fromtimestamp(start,timezone.utc).date().isoformat()
    # Keep data-sparse studies explicit instead of silently substituting another date.
    studies={
        'quality':lambda:opportunity_quality.walk(micro,bounds),
        'questions':lambda:five_questions.evaluate(micro,start,end),
        'forecast':lambda:sniper_forecast.evaluate(micro,day,cutoff=start,end=end),
        'recovery':lambda:bounce_study.evaluate(micro,start,end),
        'clock_day':lambda:sniper_clock.score([r for r in clocks if r['t']<end],day)}
    for name,fn in studies.items():
        train=[r for r in micro if r['decision']+33<start]
        if name!='clock_day' and (not any(start<=r['decision']<end for r in micro)
                                 or len(train)<40):
            report[name]=dict(status='insufficient')
            continue
        if name=='recovery' and not any('features' in r['bounce'] and not r['bounce']['instant'] for r in train):
            report[name]=dict(status='insufficient')
            continue
        try:
            report[name]=fn()
        except ValueError as exc:
            if not str(exc).startswith(('insufficient','need prior','need earlier','both outcomes')):
                raise
            report[name]=dict(status='insufficient',reason=str(exc))
    return report,snapshots


def main():
    import argparse
    from tools.ross.market_replay import isolate
    isolate()
    from tools.ross.entry_kits import replay
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sources',type=Path,nargs='+')
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--bounds',type=int,nargs='+',required=True)
    args=parser.parse_args()
    paths=[]
    for source in args.sources:
        if source.is_dir():
            paths.extend(sorted(source.rglob('*.zip')))
        else:
            paths.append(source)
    if not paths or args.output.exists():
        parser.error('supply recording ZIPs and a new output directory')
    inventory=[]
    rows=list(replay(paths,clocks=True,research=True,inventory=inventory,wide=True))
    report,snapshots=run(rows,inventory,args.bounds)
    args.output.mkdir(parents=True,exist_ok=False)
    (args.output/".gitignore").write_text("*\n",encoding="utf-8")
    for name,obj in [('inventory',inventory),('snapshots',snapshots),('summary',report)]:
        with (args.output/(name+'.json')).open('x',encoding='utf-8') as f:
            json.dump(obj,f,allow_nan=False,indent=2)
    print(args.output/'summary.json')


if __name__=='__main__':
    main()
