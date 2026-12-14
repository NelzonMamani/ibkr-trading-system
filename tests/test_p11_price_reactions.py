from dataclasses import replace
import pytest
from src.strategies.common.candles.candle_types import Candle
from src.strategies.event_earnings_reaction.price_reactions import METHODS, detect

# Prices are offsets from a prior close of $100; each tuple is (open, high, low, close).
seed=(3,3.8,2.7,3.6)
narrow=(3.4,3.7,3.1,3.45)
rise=(3.5,4.6,3.3,4.4)
cross=(4.3,5.3,4.1,5.1)
samples={
    "BEYOND_IMPLIED_MOVE":[(2.5,2.9,2,2.7),(2.7,3.8,2.6,3.7)],
    "FAILED_IMPLIED_MOVE":[(-3,-2.9,-4,-3.6),(-3.6,-2.4,-3.7,-2.5)],
    "GAP_DRIVE":[seed,rise],
    "OPENING_RANGE":[seed]+[narrow]*4+[rise],
    "OPENING_RANGE_RETEST":[seed]+[narrow]*4+[rise,(4.4,4.45,3.7,3.9),(3.9,4.8,3.8,4.7)],
    "FIRST_PULLBACK":[seed,rise,(4.4,4.45,3.8,3.95),(3.95,4.8,3.9,4.7)],
    "GAP_BASE":[seed]+[narrow]*3+[rise],
    "VWAP_RECLAIM":[seed,rise,(4.4,4.45,2.9,3.1),(3.1,4.9,3,4.7)],
    "VWAP_HOLD":[seed,rise,(4.4,4.45,3.3,4.1),(4.1,4.9,4,4.7)],
    "RANGE_EXPANSION":[seed]+[narrow]*3+[(3.4,5.2,3.3,5)],
    "FAILED_GAP":[(-3,-2.5,-4,-3.3),(-3.3,-1.7,-3.5,-1.9),(-2,.8,-2.1,.6)],
    "OPENING_TRAP":[seed]+[narrow]*4+[(3.4,3.5,2.2,2.5),(2.5,3.3,2.4,3.15)],
}


def straddle_fixture(event,spot):
    from datetime import timedelta
    from src.strategies.event_earnings_reaction.straddle import PreEarningsStraddle, OptionMark
    at=event.released_at-timedelta(minutes=1)
    expiry=event.released_at+timedelta(days=5)
    call=OptionMark(101,event.con_id,'C',spot,expiry,at,spot*.0145,spot*.0155,5,5)
    return PreEarningsStraddle(event.event_id,spot,at,at,'pre-release fixture',call,replace(call,con_id=102,right='P'))


def price_fixture(method, *,previous_close=100):
    rule,side=method.rsplit('_',1)
    sign=1 if side=='LONG' else -1
    def price(x):
        return previous_close*(1+sign*x/100)
    return [Candle(price(o),max(price(h),price(l)),min(price(h),price(l)),price(c),200)
            for o,h,l,c in samples[rule]]


@pytest.mark.parametrize('method', sorted(METHODS))
def test_direction_structure_and_invalidation(method):
    bars=price_fixture(method)
    from datetime import datetime,timezone
    from types import SimpleNamespace
    now=datetime(2026,1,1,tzinfo=timezone.utc)
    event=SimpleNamespace(con_id=42,event_id='e',released_at=now)
    kwargs=dict(straddle=straddle_fixture(event,100),event=event,as_of=now)
    result=detect(method,bars,previous_close=100,**kwargs)
    assert result is not None
    if result.direction=='LONG':
        assert result.level<bars[-1].close and result.stop<bars[-1].close
    else:
        assert result.level>bars[-1].close and result.stop>bars[-1].close
    assert detect(method,[*bars[:-1],replace(bars[-1],volume=1)],previous_close=100,**kwargs) is None


def test_straddle_must_span_known_event_and_have_synchronous_tradable_quotes():
    from datetime import datetime, timezone, timedelta
    from types import SimpleNamespace
    from src.strategies.event_earnings_reaction.straddle import implied_bounds
    t=datetime(2026,1,1,tzinfo=timezone.utc)
    event=SimpleNamespace(con_id=42,event_id='e',released_at=t)
    s=straddle_fixture(event,100)
    assert implied_bounds(s,event,t)==(97.,103.)
    for bad in (replace(s,known_at=t),replace(s,event_id="other"),
                replace(s,put=replace(s.put,right='C')),
                replace(s,call=replace(s.call,expiry=t)),
                replace(s,put=replace(s.put,strike=105)),
                replace(s,call=replace(s.call,bid_size=0)),
                replace(s,put=replace(s.put,ask=4)),
                replace(s,call=replace(s.call,at=s.call.at-timedelta(minutes=1)))):
        assert implied_bounds(bad,event,t) is None
