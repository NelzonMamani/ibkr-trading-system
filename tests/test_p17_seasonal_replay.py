from datetime import datetime, timedelta, timezone
from dataclasses import replace
import pytest

from src.domain.market_snapshot import MarketSnapshot
from src.models.data_models import TradeIntent
from src.strategies.time_based_seasonality.seasonal_replay import open_seasonal, manage_seasonal


T = datetime(2026, 12, 1, 15, tzinfo=timezone.utc)
S = timedelta(seconds=1)
END = T + timedelta(minutes=5)


def intent():
    return TradeIntent("XYZ","LONG","TimeBasedSeasonalityStrategy",.7,"Seasonal test", synthetic=True,
                       stop_loss_price=99, take_profit_price=104,
                       setup_metadata=dict(con_id=1, window_start=T.isoformat(),window_end=END.isoformat(),
                                           decision_at=T.isoformat()))


def quote(stamp, bid=100, ask=101, depth=20):
    return MarketSnapshot("XYZ",bid,ask,bid,stamp,con_id=1,bid_size=depth,ask_size=depth,
                          snapshot_complete=True,market_timestamp_utc=stamp)


def enter(**args):
    return open_seasonal(**(dict(intent=intent(),quote=quote(T),cash=2000,max_risk=10,fee_per_share=.05,as_of=T)|args))


def test_risk_capped_entry_and_partial_stop_survives_recovery():
    p = enter()
    assert p.shares == 4
    first = manage_seasonal(p, quote(T+S,98,99,2),as_of=T+S)
    assert (first.shares,first.exit_reason) == (2,"STOP")
    assert manage_seasonal(first,quote(T+S,98,99,2),as_of=T+S) == first
    last = manage_seasonal(first,quote(T+2*S,102,103,10),as_of=T+2*S)
    assert last.shares == 0 and last.net_realized == pytest.approx(-4.4)


@pytest.mark.parametrize("bid,stamp,invalidate,reason", [(104,T+S,False,"TARGET"),(100,END,False,"WINDOW_END"),
                                                       (100,T+S,True,"INVALIDATION")])
def test_exit_causes(bid,stamp,invalidate,reason):
    p = manage_seasonal(enter(), quote(stamp,bid,bid+.1), as_of=stamp, invalidated=invalidate)
    assert (p.shares,p.exit_reason)==(0,reason)


@pytest.mark.parametrize("changes",[dict(as_of=END,quote=quote(END)),dict(as_of=T+6*S),dict(cash=90),
                                    dict(quote=replace(quote(T),con_id=2)),dict(quote=quote(T,depth=0)),
                                    dict(intent=replace(intent(),synthetic=False))])
def test_entry_blockers(changes):
    assert enter(**changes) is None


def test_delayed_observation_cannot_be_followed_by_a_backdated_stop():
    seen = manage_seasonal(enter(), quote(T+S), as_of=T+3*S)
    assert manage_seasonal(seen, quote(T+2*S,98,99), as_of=T+2*S) == seen
    assert manage_seasonal(seen, quote(T+4*S,98,99), as_of=T+4*S).shares == 0
