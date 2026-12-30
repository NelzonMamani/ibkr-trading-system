"""Engine 1 evidence available by decision time. Leads never certify a catalyst."""
import re
from collections import defaultdict
from datetime import datetime,timezone,timedelta
from .canonical_news import clock,normalized,verify
from .legacy_news import classify_headline,detect_dilution,ISSUER_EVENT_MAX_AGE_SECONDS
AGE=timedelta(seconds=ISSUER_EVENT_MAX_AGE_SECONDS)

def clean(title):
    return re.sub(r'^press release ', '', normalized(title))

def subject(issuer,title):
    name=re.sub(r'\b(inc|corp|limited|ltd|plc|llc|lp|corporation|co|adr)\b.*','',normalized(issuer)).strip()
    def alias(text):
        return re.sub(r'\b(technologies|techs)\b','tech',text)
    name=alias(re.sub(r' cl [a-z]$','',name))
    t=alias(clean(title))
    if len(name)>=4 and (t+' ').startswith(name+' '):return True
    # Shortened brand in a wire headline requires a distinctive leading name and event verb.
    first=name.split(' ')[0]
    return ((len(first)>=7 or (len(first)>=6 and name==first+" tech")) and first not in ('international','technology','resources','american','national')
            and re.match(re.escape(first)+r' (signs|launches|enters|announces)\b',t) is not None)

def lead(issuer,title):
    if not subject(issuer,title):return None
    if re.search(r'patent to ',clean(title)):return None
    if detect_dilution(title):return 'DILUTION'
    t=clean(title)
    rules=[
      ('ACQUISITION',r'buyout|to be acquired|acquisition|cash deal|take private|to sell stake'),
      ('GUIDANCE',r'(sees|projects|forecasts|expects)\b.*\b(revenue|rev|growth)'),
      ('AGREEMENT',r'(exclusive memorandum of agreement|non binding mou|binding commercialization agreement)'),
      ('ANALYST',r'price target raised|cut to hold'),
      ('REGULATORY',r'fda acceptance|priority review of new drug'),
      ('FINANCING',r'upsized .*facility'),
      ('PATENT',r'announce issuance of .*patent'),
      ('PRODUCT',r'launches .*(program|product|platform)')]
    for label,pat in rules:
        if re.search(r'\b(?:'+pat+r')\b',t):return label
    if not re.search(r'\b(launches|begins|signs|wins|announces|awarded|receives|starts)\b',t):return None
    return classify_headline(t)

WINDOWS=(6,12,24,48)
HALF_LIFE_HOURS=12
HALT=re.compile(r'\b(paused due to volatility|resumed trading|trading halted)\b')

def clinical_result(symbol,issuer,title):
    # Require the ticker, a distinctive issuer token and an explicit results statement.
    parts=normalized(issuer).split()
    if not parts or len(parts[0])<6 or parts[0] in ('national','american','global','international'):
        return False
    text=clean(title)
    pat=(r'^'+re.escape(symbol.casefold())+r' (?:soars|rises|jumps|gains|climbs) as '+
         re.escape(parts[0])+r' (?:highlights|presents|reports) .{0,55}\b(?:response|efficacy|clinical) (?:data|results) (?:for|from|on) \w+')
    return bool(re.search(pat,text)) and not re.search(r'\b(?:fails?|failed|misses|withdraws|negative)\b',text)

def launch_token(symbol,title):
    # The brand must match the ticker and the product has a distinct identifier.
    m=re.search(r'\blaunches ('+re.escape(symbol.casefold())+r' [0-9]+)\b',clean(title))
    return m.group(1) if m else None


def _issuer_root(name):
    value=re.sub(r' (?:class |cl )?[a-z]$', '', normalized(name))
    return re.sub(r' (?:inc|incorporated|corp|corporation|llc|ltd|limited|plc)$','',value)

def ownership_event(symbol,issuer,title):
    """Only explicit broker wires with an exact issuer object and trailing ticker."""
    wire=re.sub(r'^\{[^}]*\}', '', title).strip().lstrip('*').strip()
    body,sep,ticker=wire.rpartition('>')
    if not sep or '>' in body or ticker.strip().upper()!=symbol.upper():return None
    expected=_issuer_root(issuer)
    if len(expected)<7 or len(expected.split())<2:return None
    insider=re.fullmatch(
        r"(?:chmn|chairman|chairwoman|director|dir|ceo|cfo|coo|president) [\w.' -]{2,60} "
        r"buys (?:[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d*) (?:shares )?of (.+)",body.strip(),re.I)
    if insider and _issuer_root(insider.group(1))==expected:return 'INSIDER_BUY'
    stake=re.fullmatch(
        r"[\w.,'()& -]{3,110}, affiliates report stake in (.+)",body.strip(),re.I)
    if stake and _issuer_root(stake.group(1))==expected:return 'STAKE_DISCLOSURE'
    return None

def _available(record, received, field="available_utc"):
    if field not in record:
        return received
    available = clock(record[field])
    if available < received:
        raise ValueError("Availability predates receipt")
    return available


class News:
    def __init__(self,broker_zone=None,window_hours=6,*,ownership=False,placement_zone=None):
        self.ownership=ownership
        self.placement_zone=placement_zone
        if window_hours not in WINDOWS:raise ValueError('unsupported headline window')
        self.window_hours=window_hours
        self.titles=defaultdict(dict)
        self.broker_zone=broker_zone
        self.items=defaultdict(dict)
        self.attempt={}
        self.broker={}
        self.rss={}
    def add(self,r):
        key=r['symbol'],int(r['con_id'])
        if not r.get('batch_received') or not r.get('received_utc'):return
        try:
            ready = max(_available(r, clock(r['batch_received']), 'batch_available'),
                        _available(r, clock(r['received_utc'])))
        except (ValueError, OverflowError):
            return
        def mark(table,at):table[key]=min(at,table.get(key,at))
        mark(self.attempt,ready)
        for field in ('headlines','ibkr_events'):
            for h in r.get(field) or []:
                title=h.get('headline') or ''
                if not title:continue
                try:
                    received = clock(h.get('received_utc') or h.get('fetched_at'))
                    at = max(ready, _available(h, received))
                except (ValueError, OverflowError):
                    continue
                mark(self.rss if field=='headlines' else self.broker,at)
                try:
                    raw=h.get('published_at') or h.get('published_raw')
                    if not raw:continue
                    pub=datetime.fromisoformat(raw)
                    if pub.tzinfo is None:
                        if field!='ibkr_events' or self.broker_zone is None:continue
                        pub=pub.replace(tzinfo=self.broker_zone)
                    if pub > received:continue
                except ValueError:continue
                title_key=normalized(title),pub
                self.titles[key][title_key]=min(at,self.titles[key].get(title_key,at))
                if not pub<=at<=pub+timedelta(hours=max(WINDOWS)):continue
                issuer=r.get('issuer') or ''
                kind=lead(issuer,title)
                if not kind and self.ownership and field=='ibkr_events':
                    kind=ownership_event(key[0],issuer,title)
                if not kind and clinical_result(key[0],issuer,title):
                    kind='CLINICAL_DATA'
                if (not kind and field=='ibkr_events' and issuer and launch_token(key[0],title)
                    and clean(title).startswith(key[0].casefold()+' launches ')):
                    kind='BRAND_FOLLOWUP'
                ident=h.get('article_sha256') or h.get('evidence_id')
                if not kind or not ident:continue
                if h.get('retained_veto') or h.get('dilution_or_offering') or detect_dilution(title):
                    kind='DILUTION'
                entry=(at,kind,ident)
                # A later veto must remain observable from its own receipt onward.
                # Keep the first affirmative and first risk receipt independently.
                event_key = (*title_key, kind == 'DILUTION')
                self.items[key][event_key] = min(self.items[key].get(event_key, entry), entry)

    def evaluate(self,s,c,now,hours=None,*,hold=True):
        hours=self.window_hours if hours is None else hours
        if hours not in WINDOWS:raise ValueError('unsupported headline window')
        start=now-timedelta(hours=hours)
        k=s,c
        found=[]
        items=self.items.get(k,{})
        for (title,pub,_),(at,kind,ident) in items.items():
            if at>now:continue
            if pub<start:
                # A known placement is still a review flag after the positive window expires.
                # This never extends the lifetime of affirmative evidence.
                if (not hold or kind!='DILUTION' or self.placement_zone is None
                        or not re.search(r'\bprivate placements?\b',title)
                        or now.astimezone(self.placement_zone).date()!=pub.astimezone(self.placement_zone).date()):
                    continue
            anchor=pub
            if kind=='BRAND_FOLLOWUP':
                # The earlier, issuer-attributed product launch must already be observable.
                token=launch_token(s,title)
                anchors=[p for (t,p,_risk),(a,cat,_) in items.items()
                         if cat=='PRODUCT' and a<=now and p<=pub<=p+timedelta(hours=1)
                         and launch_token(s,t)==token]
                if not anchors:continue
                anchor=min(anchors)
            found.append((anchor,kind,ident))
        if found:
            ids=sorted({ident for _,_,ident in found})
            if any(kind=='DILUTION' for _,kind,_ in found):return 'RISK_REVIEW',ids,0.
            age_hours=(now-max(p for p,_,_ in found)).total_seconds()/3600
            return 'LEAD',ids,2**(-age_hours/HALF_LIFE_HOURS)
        if any(k in table and table[k]<=now for table in (self.rss,self.broker)):
            current=[title for (title,pub),at in self.titles.get(k,{}).items() if at<=now and pub>=start]
            if not current:return 'EXPIRED_OR_UNTIMED',[],0.
            if all(HALT.search(t) for t in current):return 'HALT_ONLY',[],0.
            return 'NO_ELIGIBLE_EVENT',[],0.
        if k in self.attempt and self.attempt[k]<=now:return 'NO_HEADLINE',[],0.
        return 'NO_RESULT',[],0.

    def decision(self,s,c,now):
        return self.evaluate(s,c,now)[:2]

def apply_news(row,now):
    e=row['engine1_news']
    s,c=row['symbol'],row['con_id']
    reason,ids,score=e['cache'].evaluate(s,c,now,e.get('window_hours'))
    strict=verify(e.get('events',()),s,c,e.get('issuer_id'),now.isoformat(),AGE)
    if reason=='RISK_REVIEW' or strict['status']=='REVIEW_NEGATIVE':status='REVIEW_NEGATIVE'
    elif strict['status']=='PASS':status='PASS';ids=strict['article_ids']
    elif reason=='LEAD':status='PROVISIONAL'
    else:status='UNKNOWN'
    return dict(row,catalyst=True if status=='PASS' else False if status=='REVIEW_NEGATIVE' else None,
                catalyst_status=status,catalyst_reason=reason,news_ids=ids,allow_one_soft=True,
                catalyst_relevance=score if status=='PROVISIONAL' else float(status=='PASS'))
