"""Offline paired entry trials. Cents, UTC seconds, no broker interfaces."""
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from math import ceil, floor, isfinite
import json

from tools.ross.adaptive_trail import AdaptiveTrail
from src.strategies.ross_momentum.observation_stream import _combine, _valid


def stamp(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError("timezone required")
    return dt.timestamp()


def decode(row, epoch):
    _, received, connection, stream, symbol, cid, requested, field, raw, live, conflict, error = row
    if (connection != str(epoch) or live != '1' or conflict not in ('','False') or error
            or symbol in ('SPY','QQQ')):
        return
    at = stamp(received)
    if stamp(requested) > at:
        return
    data = json.loads(raw)
    identity = (symbol,int(cid))
    if field == 'rt_volume':
        price = float(data['price'])
        market = data['market_ms']/1000
        if (data.get('fresh') is True and 0 <= at-market <= 2 and 0 < price < 1e8
                and float(data['size_raw']) > 0):
            return identity,(at,price*100,market,int(stream))
    elif field == 'paired_book':
        if (data['epoch'] != epoch or data['stream'] != int(stream)
                or (data['symbol'],data['con_id']) != identity or data['received'] != received
                or not 0 <= at-data['second'] <= 2 or stamp(data['sent']) > at):
            return
        b,a,bs,az = [float(data[k]) for k in ('bid','ask','bid_size','ask_size')]
        if 0 < b <= a < 1e8 and 0 < min(bs,az) and all(map(isfinite,(bs,az))):
            return identity,(at,round(b*100,6),round(a*100,6),(int(stream),data['id']),bs,az)


def bars(records, epoch):
    groups = defaultdict(dict)
    for r in records:
        if r['execution_allowed'] is not False or r['connection_epoch'] != epoch:
            raise ValueError("unbound chart")
        k = r['symbol'],r['con_id'],r['request_id']
        t = int(r['start'])
        v = Decimal(r['volume'])
        price = tuple(map(float,r['ohlc']))
        receipt = stamp(r['received_utc'])
        if t%5 or receipt < t+5 or not _valid(price,v):
            continue
        row = ((t,price,int(v)),receipt)
        prior = groups[k].get(t,row)
        groups[k][t] = prior if prior and prior[0]==row[0] else None
    for key,items in groups.items():
        chart = {}
        for t in sorted(items):
            if t%10 or not items[t] or not items.get(t+5):
                continue
            left,right = items[t],items[t+5]
            if left[1]>right[1]:
                continue
            merged = _combine([left[0],right[0]])
            if merged:
                chart[t] = (tuple(round(x*100,6) for x in merged[1]),merged[2],right[1])
        yield key,chart


def outcome(books, i, stop, target, trigger, policy):
    entry,bid,ask,stream,*_ = books[i]
    if bid<=stop or ask>=target:
        return dict(state='INVALID')
    previous=entry
    below=None
    trail=AdaptiveTrail(datetime.fromtimestamp(entry,timezone.utc),ask,stop,30)
    for j in range(i+1,len(books)):
        at,b,a,source,*_ = books[j]
        if source!=stream or at-previous>2:
            return dict(state='GAP')
        if at<=previous:
            continue
        previous=at
        age=at-entry
        if b<=stop:
            reason='STOP'
        elif b>=target:
            reason='TARGET'
        elif age>=30:
            reason='TIME'
        elif policy=='D' and age<=2 and b<trigger:
            if below is None:
                below=age
            if age-below<.25:
                continue
            reason='FAILED'
        elif policy=='E':
            trail.bid(datetime.fromtimestamp(at,timezone.utc),b)
            if not trail.exit:
                continue
            reason=trail.exit['reason']
        else:
            below=None
            continue
        return dict(state=reason,gross=round(min(target,b)-ask,6),seconds=round(age,4))
    return dict(state='INCOMPLETE')


def future_bid(books, i, seconds=5):
    start,_,_,source,*_=books[i]
    previous=start
    for j in range(i+1,len(books)):
        at,b,_,stream,*_=books[j]
        if stream!=source or at-previous>2:
            return None
        if at-start>=seconds:
            return b
        previous=at
    return None


def trend(chart, edge, width, seen):
    end=edge//width*width
    rows=[chart.get(t) for t in range(end-width,end,10)]
    if any(not x or x[2]>seen for x in rows):
        return None
    return rows[-1][0][3]>rows[0][0][0]


def opportunity(chart,t,books,tape,*,wide=False):
    if t-10 not in chart:
        return
    (o,h,l,c),v,seen = chart[t]
    (po,ph,pl,pc),pv,prior = chart[t-10]
    if not (pc>po and c<o and l>pl and c>=po and prior<=seen<t+12):
        return
    edge=t+10
    stop=ceil(l)-1
    trigger=floor(h)+1
    risk=trigger-stop
    target=trigger+2*risk
    if stop<=0:
        return
    result=dict(edge=edge,stop=stop,trigger=trigger,target=target,execution_allowed=False,
                forecast='ABSTAIN',cross=None,arms={})
    arms=result['arms']
    nxt=chart.get(edge)
    if nxt:
        low,high=nxt[0][2],nxt[0][1]
        result['cross']=None if low<=stop and high>=trigger else high>=trigger
    start=bisect_left(books,(seen,))
    initial=books[start] if start<len(books) and books[start][0]<min(edge+2,seen+1) else None
    def enter(name,j,policy='fixed'):
        at,b,a=books[j][:3]
        arms[name]=dict(outcome(books,j,stop,target,trigger,policy),ask=a,bid=b,delay=round(at-edge,4))
    if initial:
        at,b,a,source,bs,az=initial
        if stop<b<=a<trigger:
            from tools.ross.sniper_forecast import features, barrier
            result["prefix"]=features(chart,t,books,start,stop,trigger)
            result["break_before_stop"]=barrier(books,start,stop,trigger,edge+10)
            enter('A',start)
            # Freeze prediction at A's entry. Evaluate only future receipts.
            from tools.ross.opportunity_quality import context
            result["quality_context"]=context(chart,t,books,start,stop)
            from tools.ross.five_questions import labels
            result["future_labels"]=labels(books,start,stop)
            from tools.ross.bounce_study import study
            result["bounce"]=study(result,books,start)
            from tools.ross.wave_replay import observe
            result["trial"]=observe(result,books,start,base=result["bounce"])
            if "at" in result["bounce"]:
                from tools.ross.bounce_study import delayed
                result["bounce"]["delayed"]=delayed(result,books,start)
            result['forecast']='UP'  if c-l >= (h-l)/2 and v<pv and bs>az else 'OTHER'
            result['decision']=at
            result['early_bid']=b
            result['minute']=trend(chart,edge,60,seen)
            result['five_minute']=trend(chart,edge,300,seen)
            result['score_bid']=future_bid(books,start)
            result['queue']=(bs-az)/(bs+az)
            result['recovery']=(c-l)/(h-l)
            result['quiet']=v<pv
            if result['forecast']=='UP' and a-b <= (a-stop)/2:
                enter('A_FILTER',start)
            support=pc
            if l<support<=b and bs>az and v<pv:
                enter('B',start)
    # Receipt-confirmed third-bar breakout with the next ask. No later retry.
    for j in range(bisect_left(tape,(float(edge),)),len(tape)):
        at,price,market,stream=tape[j]
        if at>=edge+10:
            break
        if market<edge:
            continue
        if price<=stop:
            result['blocked']='TRADE_STOP'
            break
        if price<trigger:
            continue
        if at<seen:
            result['blocked']='LATE_CHART'
            break
        i=bisect_left(books,(at,))
        if i>=len(books) or books[i][0]>=edge+10 or books[i][0]-at>1 or books[i][3][0]!=stream:
            result['blocked']='NO_CROSS_BOOK'
            break
        _,bid,ask=books[i][:3]
        if not stop<bid<=ask or not trigger<=ask<target:
            result['blocked']='PRICE'
            break
        if wide:
            from tools.ross.exit_matrix import evaluate
            result['exit_matrix']={'ROSS':evaluate(books,i,stop,trigger)}
        for name in ('ROSS','D','E'):
            enter(name,i,name)
        if trend(chart,edge,60,seen) and trend(chart,edge,300,seen):
            enter('E_TREND',i,'E')
        if bid>=trigger and ask-trigger<=risk/2 and ask-bid<=risk/2:
            enter('C',i)
        break
    return result


def run_segment(windows, *, clocks=False, research=False, wide=False):
    epoch=windows[0][0]['connection_epoch']
    quotes,tape=defaultdict(list),defaultdict(list)
    records=[]
    for m,halves,books,trades in windows:
        if m['connection_epoch']!=epoch or m['execution_allowed'] is not False:
            raise ValueError('invalid segment')
        records.extend(halves)
        if m.get('quote_events_dropped',0):
            continue
        for raw,dest in ((books,quotes),(trades,tape)):
            for row in raw:
                item=decode(row,epoch)
                if item:
                    dest[item[0]].append(item[1])
    for group in (quotes,tape):
        for series in group.values():
            series.sort(key=lambda v:v[0])
    if clocks:
        from tools.ross.sniper_clock import trials
        for clock in trials(records,epoch,quotes,tape,bars(records,epoch)):
            yield dict(clock, clock_trial=True) if research else clock
        if not research:
            return
    research_done=set()
    done=set()
    for key,chart in bars(records,epoch):
        identity=key[:2]
        for t in chart:
            if research:
                from tools.ross.research_setups import scan
                for arm in scan(chart,t,quotes[identity]):
                    tag=(identity,t,arm['family'])
                    if tag not in research_done:
                        if wide:
                            from tools.ross.exit_matrix import evaluate
                            series=quotes[identity]
                            i=bisect_left(series,(arm['decision'],))
                            arm['exit_matrix']={arm['family']:evaluate(series,i,arm['stop'],arm['trigger'])}
                        research_done.add(tag)
                        yield dict(arm,symbol=key[0],cid=key[1],request=key[2],epoch=epoch)
            if (identity,t) in done:
                continue
            result=opportunity(chart,t,quotes[identity],tape[identity],wide=wide)
            if result:
                if research and 'decision' in result:
                    at=result['decision']
                    series=quotes[identity]
                    if wide:
                        from tools.ross.exit_matrix import evaluate
                        result.setdefault('exit_matrix',{})['MICRO']=evaluate(
                            series,bisect_left(series,(at,)),result['stop'],result['trigger'])
                    result.update(family='MICRO',path8=series[bisect_left(series,(at,)):bisect_left(series,(at+33,))])
                done.add((identity,t))
                yield dict(result,symbol=key[0],cid=key[1],request=key[2],epoch=epoch)


def replay(paths, *, clocks=False, research=False, inventory=None, wide=False):
    """Replay original files or collector bundles, splitting outages and reconnects."""
    from tools.ross.review_sessions import ordered_archives
    import csv
    from io import BytesIO, TextIOWrapper
    from zipfile import ZipFile
    windows=[]
    previous=None
    for start,digest,raw in ordered_archives(paths):
        with ZipFile(BytesIO(raw)) as z:
            meta=json.loads(z.read('metadata.json'))
            if meta.get('execution_allowed') is not False:
                raise ValueError('expected a read-only recording')
            if inventory is not None:
                inventory.append(dict(sha256=digest,start=start.timestamp(),
                                      detailed={'focus_bars.jsonl','quote_events.csv'}<=set(z.namelist())))
            if 'focus_bars.jsonl' not in z.namelist() or 'quote_events.csv' not in z.namelist():
                yield from run_segment(windows,clocks=clocks,research=research,wide=wide) if windows else ()
                windows=[]
                continue
            if windows and (abs(start.timestamp()-previous)>1 or
                            windows[-1][0]['connection_epoch']!=meta['connection_epoch']):
                yield from run_segment(windows,clocks=clocks,research=research,wide=wide)
                windows=[]
            previous=stamp(meta['capture_end_utc'])
            records=[r for r in map(json.loads,z.open('focus_bars.jsonl'))
                     if r['kind']=='TRADES_5S' and r['symbol'] not in ('SPY','QQQ')]
            quotes,trades=[],[]
            with TextIOWrapper(z.open('quote_events.csv')) as f:
                it=csv.reader(f)
                header=next(it)
                if header[7:9]!=['field','value'] or len(header)!=12:
                    raise ValueError('unknown quote format')
                for row in it:
                    if row[7]=='paired_book':
                        quotes.append(row)
                    elif row[7]=='rt_volume':
                        trades.append(row)
            windows.append((meta,records,quotes,trades))
    if windows:
        yield from run_segment(windows,clocks=clocks,research=research,wide=wide)


if __name__=='__main__':
    from tools.ross.market_replay import isolate
    import argparse
    from pathlib import Path
    isolate()
    parser=argparse.ArgumentParser()
    parser.add_argument('archives',type=Path,nargs='+')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--clocks',action='store_true')
    args=parser.parse_args()
    rows=list(replay(args.archives,clocks=args.clocks))
    with args.output.open('x',encoding='utf-8') as destination:
        for row in rows:
            print(json.dumps(row,allow_nan=False),file=destination)
