"""Isolated Engine 1 selection rules for offline experiments."""
from math import isfinite

def positive(x):
    return type(x) in (float,int) and isfinite(x) and x>0

def select(facts):
    """Strict baseline and explicit opt-in one softer pillar. Unknown stays unknown."""
    failures=[]
    session=facts.get('session','RTH')
    if session not in ('PRE','RTH','AH'):failures.append('session')
    if facts.get('halted') or facts.get('restricted'):failures.append('restriction')
    flexible=facts.get('allow_one_soft') is True
    absent=flexible and facts.get('volume') is None and facts.get('rvol') is None
    for key,lo,hi in [('price',1,20),('volume',100000 if session=='PRE' else 1000000,float('inf'))]:
        x=facts.get(key)
        if key=='volume' and absent:continue
        if not positive(x) or not lo<=x<=hi:failures.append(key)
    soft=[]
    for key,threshold,floor in [('gain_pct',10,5),('rvol',5,2),('float_shares',20000000,50000000)]:
        x=facts.get(key)
        if key=='float_shares' and 'float_band' in facts:
            b=facts['float_band']
            if b in ('FLEXIBLE','UNKNOWN') or (b=='STANDARD' and facts.get('float_reason') in ('SINGLE','PRIOR_SINGLE','PRIOR_PAIR','YAHOO_CONFLICT','YAHOO_SINGLE')):soft.append(key)
            elif b!='STANDARD':failures.append(key)
            continue
        if key=='rvol' and flexible and x is None:
            soft.append(key)
            continue
        if not positive(x) or (x>floor if key=='float_shares' else x<floor):failures.append(key)
        elif x>threshold if key=='float_shares' else x<threshold:soft.append(key)
    if flexible and facts.get('catalyst_status') in ('UNKNOWN','PROVISIONAL') and facts.get('catalyst') is None:
        soft.append('catalyst')
    elif facts.get('catalyst') is not True:failures.append('catalyst')
    if len(soft)>1 or facts.get('allow_one_soft') is not True:failures.extend(soft)
    return not failures,tuple(failures)
