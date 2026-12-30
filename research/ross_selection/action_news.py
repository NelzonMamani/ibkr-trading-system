import re
from .engine1_rvol import stamp
from datetime import datetime
ACTION=re.compile(r'\b(?:split|consolidation of shares|share consolidation|offering|dilution|dilutive|merger|repurchase|buyback|warrants?|stock dividend|share issuance|issues shares|private placement|reverse takeover|symbol change|ticker change|lock.up expiration|at.the.market|registered direct)\b',re.I)
def ingest(cache,news):
    for group in news.values():
        for r in group:
            if not r.get('received_utc') or not r.get('con_id'):continue
            for event in (r.get('headlines') or [])+(r.get('ibkr_events') or []):
                if not (event.get('dilution_or_offering') or ACTION.search(event.get('headline') or '')):continue
                received=max(stamp(r['received_utc']),stamp(event.get('received_utc') or event.get('fetched_at') or r['received_utc']))
                pub=str(event.get('published_raw') or event.get('first_seen_at') or '')[:10]
                try:date=datetime.fromisoformat(pub).date()
                except ValueError:date=None
                ident = event.get('article_sha256') or event.get('evidence_id')
                published = event.get('published_raw') or event.get('published_at')
                article = (ident, published, event.get('headline')) if ident and published else None
                cache.action(r['symbol'], int(r['con_id']), received, date, article=article)
