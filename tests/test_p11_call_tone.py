from dataclasses import replace
from datetime import datetime, timezone, timedelta
import pytest
from src.strategies.event_earnings_reaction.call_tone import (
    CallPanel, CallRecord, ToneLexicon, classify_call)

NOW = datetime(2026, 11, 2, 14, 35, tzinfo=timezone.utc)


def call_sample(method='CALL_QA_REVERSAL', sign=1, *, symbol='TEST', con_id=42,
                event_id='earn-4', release_at=None, as_of=NOW):
    release = release_at or as_of-timedelta(hours=3)
    records = []
    def words(sentiment):
        return 'neutral '*50 + ('gain ' if sentiment>0 else 'loss ')*abs(sentiment)
    for i in range(5):
        t = release-timedelta(days=91*(4-i))
        p, q = 0, 0
        if i==4:
            p = sign*6 if method=='CALL_PREPARED_TONE_SHIFT' else (-sign*5 if method=='CALL_QA_REVERSAL' else 0)
            q = sign*6
        records.append(CallRecord(symbol,con_id,event_id if i==4 else f'prior-{i}',
            2025 + i//4,1+i%4,t,t+timedelta(minutes=30),t+timedelta(minutes=31),
            t+timedelta(minutes=32),'fixture',words(p),words(q),True))
    lex = ToneLexicon(frozenset({'gain'}),frozenset({'loss'}),release-timedelta(days=500),'fixture lexicon')
    return CallPanel(lex,tuple(records[:-1]),records[-1])


def get(method,p):
    return classify_call(method,p,symbol='TEST',con_id=42,event_id='earn-4',
                         release_at=NOW-timedelta(hours=3),as_of=NOW)


@pytest.mark.parametrize('method',['CALL_PREPARED_TONE_SHIFT','CALL_QA_INCREMENTAL_TONE','CALL_QA_REVERSAL'])
@pytest.mark.parametrize('sign',[1,-1])
def test_direction(method,sign):
    assert get(method,call_sample(method,sign))==('BULLISH' if sign==1 else 'BEARISH')


@pytest.mark.parametrize('fault',['different_symbol','missing_quarter','future_vintage','partial','thin','future_lexicon','late_history','same_sign'])
def test_bad_calls(fault):
    p=call_sample()
    if fault=='different_symbol': p=replace(p,current=replace(p.current,symbol='OTHER'))
    if fault=='missing_quarter': p=replace(p,prior=p.prior[1:])
    if fault=='future_vintage': p=replace(p,current=replace(p.current,observed_at=NOW+timedelta(seconds=1)))
    if fault=='partial': p=replace(p,current=replace(p.current,complete=False))
    if fault=='thin': p=replace(p,current=replace(p.current,management_answers_text='gain'))
    if fault=='future_lexicon': p=replace(p,lexicon=replace(p.lexicon,frozen_at=NOW))
    if fault=='late_history': p=replace(p,prior=(*p.prior[:-1],replace(p.prior[-1],observed_at=NOW)))
    if fault=='same_sign': p=replace(p,current=replace(p.current,prepared_management_text=p.current.management_answers_text))
    assert get('CALL_QA_REVERSAL',p) is None
