"""Offline catalyst control. Trusted upstream validation is required for article content."""
from datetime import datetime, timedelta, timezone
from collections import Counter
import re,unicodedata

def clock(value):
    if not isinstance(value,str):raise ValueError('missing timestamp')
    t=datetime.fromisoformat(value.replace('Z','+00:00'))
    if t.utcoffset() is None:raise ValueError('missing timezone')
    return t.astimezone(timezone.utc)

def normalized(title):
    return ' '.join(re.findall(r'\w+',unicodedata.normalize('NFKC',re.sub(r'^\{[^}]*\}','',title)).casefold()))

def verify(events,symbol,con_id,issuer_id,as_of,max_age=timedelta(hours=24)):
    now=clock(as_of);reasons=Counter();seen={};selected={};conflicts=set();veto=False
    def report(status):
        return dict(status=status,execution_allowed=False,article_ids=sorted(selected.values()),reasons=dict(reasons))
    if not symbol or not issuer_id or type(con_id)!=int or con_id<=0:
        reasons['identity_missing']+=1;return report('UNKNOWN')
    for e in events:
        try:received=clock(e.get('received'))
        except (ValueError,TypeError):reasons['receipt_unusable']+=1;continue
        if received>now:continue
        if (e.get('symbol'),e.get('con_id'),e.get('issuer_id'))!=(symbol,con_id,issuer_id):
            reasons['identity_mismatch']+=1;continue
        try:pub=clock(e.get('published'))
        except (ValueError,TypeError):reasons['publication_unusable']+=1;continue
        if pub>received:reasons['future_publication']+=1;continue
        if now-pub>max_age:reasons['stale']+=1;continue
        provider=e.get('provider');article=e.get('article');title=normalized(e.get('headline') or '')
        if not (provider and article and title):reasons['missing_provenance']+=1;continue
        key=provider,article;identity=(title,pub)
        if key in seen and seen[key]!=identity:
            conflicts.add(key);reasons['identity_conflict']+=1
        seen[key]=identity
        if not e.get('event_type') or e.get('issuer_subject') is not True:
            reasons['unattributed']+=1;continue
        if e.get('negative') is True:veto=True
        if e.get('canonical_verified') is not True or e.get('qualified') is not True:
            reasons['canonical_review_required']+=1;continue
        try:verified=clock(e.get('verified_at'))
        except (ValueError,TypeError):reasons['verification_unusable']+=1;continue
        if not received<=verified<=now:reasons['verification_not_available']+=1;continue
        # A normalized headline is a conservative syndication key, never a count of independent sources.
        group=(title,e['event_type'])
        if group in selected:reasons['duplicate']+=1
        selected[group]=min(selected.get(group,provider+':'+article),provider+':'+article)
    if veto or conflicts:
        selected.clear();return report('REVIEW_NEGATIVE' if veto else 'UNKNOWN')
    return report('PASS' if selected else 'UNKNOWN')
