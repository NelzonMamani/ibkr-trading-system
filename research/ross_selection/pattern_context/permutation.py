"""Time-separated pattern/market context filter audit.

Training labels may select a rule; holdout labels never select parameters.
Unknown context fails a required gate. Return metrics distinguish modeled
closed trades, unresolved entries and nonfills. No order APIs.
"""
from itertools import product
from math import isfinite
from dataclasses import dataclass,asdict
from collections import Counter
from datetime import date

MOMENTUM=frozenset({
 'SF_GAP_AND_GO','SF_GAP_CONTINUATION','SF_OPENING_RANGE_BREAKOUT','SF_PREMARKET_HIGH_BREAK',
 'SF_FIRST_PULLBACK','SF_SECOND_PULLBACK','SF_MICRO_PULLBACK','SF_BULL_FLAG','SF_TIGHT_FLAG',
 'SF_FLAT_TOP_BREAKOUT','SF_ASCENDING_TRIANGLE','SF_MOMENTUM_STAIRCASE','SF_PARABOLIC_CONTINUATION',
 'SF_KEY_LEVEL_BREAK','SF_KEY_LEVEL_RECLAIM','SF_HIGH_OF_DAY_BREAK','SF_VWAP_RECLAIM',
 'SF_ABCD_CONTINUATION','SF_CUP_AND_HANDLE_INTRADAY','SF_RANGE_EXPANSION','SF_OPENING_DRIVE'})
PULLBACK=frozenset({'SF_FIRST_PULLBACK','SF_SECOND_PULLBACK','SF_MICRO_PULLBACK','SF_BULL_FLAG','SF_TIGHT_FLAG','SF_ABCD_CONTINUATION','SF_VWAP_RECLAIM'})
LEVEL=frozenset({'SF_GAP_AND_GO','SF_GAP_CONTINUATION','SF_OPENING_RANGE_BREAKOUT','SF_PREMARKET_HIGH_BREAK','SF_FLAT_TOP_BREAKOUT','SF_ASCENDING_TRIANGLE','SF_KEY_LEVEL_BREAK','SF_KEY_LEVEL_RECLAIM','SF_HIGH_OF_DAY_BREAK'})
ADVERSE=frozenset({'SF_FAILED_BREAKOUT','SF_BULL_TRAP','SF_FAILED_GAP_REVERSAL','SF_OPENING_RANGE_BREAKDOWN','SF_LOW_OF_DAY_BREAK','SF_LATE_DAY_BREAKDOWN','SF_VWAP_FADE','SF_HEAD_AND_SHOULDERS'})

@dataclass(frozen=True)
class Rule:
    family:str='all'
    volume:float|None=None
    return30:float|None=None
    green:float|None=None
    depth:float|None=None
    vwap:float|None=None
    macd:float|None=None
    confluence:int|None=None
    bid_up:bool=False

    def gates(self):
        return (('family',self.family),('volume',self.volume),('return30',self.return30),
                ('green',self.green),('depth',self.depth),('vwap',self.vwap),
                ('macd',self.macd),('confluence',self.confluence),('bid_up',self.bid_up))

def _known_at_least(value,threshold):
    return threshold is None or (type(value) in (int,float) and isfinite(value) and value>=threshold)

def gate(name,value,row):
    f=row.get('ctx',{});families=set(row['event']['families'])
    if name=='family':
        if value=='all':return True
        if value=='momentum':return bool(families&MOMENTUM)
        if value=='momentum_no_adverse':return bool(families&MOMENTUM) and not families&ADVERSE
        if value=='pullback':return bool(families&PULLBACK) and not families&ADVERSE
        if value=='level':return bool(families&LEVEL) and not families&ADVERSE
        raise ValueError('unknown family group')
    if name=='bid_up':return not value or _known_at_least(row.get('bid_gain_3s'),1)
    if name=='depth':return _known_at_least(row.get('depth_ratio'),value)
    field={'volume':'volume_ratio_10_to_50','return30':'return_bps_30','green':'green_volume_fraction_30',
           'vwap':'vwap_proxy_bps_60','macd':'native_macd_hist_bps','confluence':'same_family_timeframes'}[name]
    return _known_at_least(f.get(field),value)

def passes(rule,row):
    return all(gate(n,v,row) for n,v in rule.gates())

# Fixed grid defined before reading outcomes. Missing evidence is never filled.
OPTIONS=(
 ('family',('all','momentum','momentum_no_adverse','pullback','level')),
 ('volume',(None,.75,1.25,2.)),
 ('return30',(None,0.,25.,50.)),
 ('green',(None,.5,.65)),
 ('depth',(None,1.5,2.)),
 ('vwap',(None,0.)),
 ('macd',(None,0.)),
 ('confluence',(None,2)),
 ('bid_up',(False,True)),
)

def summary(rows,lane='strict',cost='normal'):
    states=Counter();wins=closed=unresolved=0;net=0.;max_loss=0.
    for row in rows:
        x=row[cost][lane];states[x['status']]+=1
        if x['status']=='closed':
            assert x.get('end') is not None and isfinite(x['cents'])
            closed+=1;wins+=x['cents']>0;net+=x['cents'];max_loss=min(max_loss,x['cents'])
        elif x.get('filled') is not None:unresolved+=1
    return {'candidates':len(rows),'closed':closed,'wins':wins,'unresolved':unresolved,
            'win_rate':wins/closed if closed else None,'conservative_win_rate':wins/(closed+unresolved) if closed+unresolved else None,
            'closed_net_usd':round(net/100,6),'max_closed_loss_usd':round(max_loss/100,6),'states':dict(states)}

def mask_members(mask):
    while mask:
        low=mask&-mask;yield low.bit_length()-1;mask^=low

def search(train,*,min_closed=10,min_days=2,lane='strict',cost='normal'):
    """Score training data only; return a fixed winner or None.
    
    Score subtracts a documented $2 qualification penalty per unresolved position;
    this is not imputed P&L. No rule is promoted unless at least min_closed
    priced trades occur across min_days and the adjusted score is positive.
    A caller must evaluate the returned rule on separate untouched dates.
    """
    keys=[name for name,_ in OPTIONS]
    masks={}
    for name,values in OPTIONS:
        for value in values:
            mask=0
            for i,row in enumerate(train):
                if gate(name,value,row):mask|=1<<i
            masks[name,value]=mask
    all_mask=(1<<len(train))-1;closed_mask=unresolved_mask=0
    payouts=[0.]*len(train);days=[r['day'] for r in train]
    for i,row in enumerate(train):
        x=row[cost][lane]
        if x['status']=='closed':
            closed_mask|=1<<i;payouts[i]=x['cents']
        elif x.get('filled') is not None:unresolved_mask|=1<<i
    best=None;best_key=None;qualifying=0;tried=0;positive=0
    # Deduplicate equivalent training masks for counting robustness, report
    # number of rules separately from number of unique selected populations.
    distinct=set()
    for vals in product(*(values for _,values in OPTIONS)):
        tried+=1
        mask=all_mask
        for key,value in zip(keys,vals):
            mask&=masks[key,value]
            if not mask:break
        distinct.add(mask)
        c=mask&closed_mask;num=c.bit_count()
        if num<min_closed:continue
        indices=list(mask_members(c))
        if len({days[i] for i in indices})<min_days:continue
        qualifying+=1
        net=sum(payouts[i] for i in indices);unknown=(mask&unresolved_mask).bit_count()
        score=net-200*unknown
        if score<=0:continue
        positive+=1
        constraints=sum(v is not None and v is not False and v!='all' for v in vals)
        quality=(round(score,9),num,-unknown,-constraints,mask.bit_count())
        if best_key is None or quality>best_key:
            best_key=quality;best=(Rule(**dict(zip(keys,vals))),mask)
    return {'tried':tried,'distinct_training_masks':len(distinct),'qualifying':qualifying,
            'positive_adjusted':positive,'rule':asdict(best[0]) if best else None,
            'train':summary([train[i] for i in mask_members(best[1])],lane,cost) if best else None,
            'training_score_usd':round(best_key[0]/100,6) if best else None,
            'min_closed':min_closed,'min_days':min_days,'lane':lane,'cost':cost}

def compare(train,holdout,lane='strict',cost='normal',min_closed=10):
    # Enforce chronological date split, not random overlapping chart frames.
    if not train or not holdout or max(r['day'] for r in train)>=min(r['day'] for r in holdout):
        raise ValueError('require nonoverlapping chronological training and holdout')
    chosen=search(train,min_closed=min_closed,lane=lane,cost=cost)
    chosen['holdout_baseline']=summary(holdout,lane,cost)
    chosen['train_baseline']=summary(train,lane,cost)
    if chosen['rule'] is not None:
        r=Rule(**chosen['rule'])
        chosen['holdout']=summary([x for x in holdout if passes(r,x)],lane,cost)
        chosen['all_sample']=summary([x for x in train+holdout if passes(r,x)],lane,cost)
    else:chosen['holdout']=None
    return chosen
