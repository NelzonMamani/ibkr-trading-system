from datetime import timedelta
from test_ross_impulse_exits import T, trial
from src.strategies.ross_momentum.level1_pressure import Pressure
from src.strategies.ross_momentum.impulse_exits import simulate, path
import pytest


def book(events):
    x = trial([])
    x.update(epoch=1, stream=4, requested=T.isoformat(), con_id=3, tape=[])
    for i, (field, value) in enumerate(
        [("bid", 1), ("ask", 1.02), ("ask_size", 10), ("bid_size", 50)] + events
    ):
        x["tape"].append(
            dict(
                sequence=i + 1,
                received_utc=(T + timedelta(seconds=i / 10)).isoformat(),
                field=field,
                value=value,
                symbol="X",
                con_id=3,
                connection_epoch=1,
                stream_id=4,
                requested_utc=T.isoformat(),
                broker_error="",
                feed_conflict="",
                market_data_type="1",
            )
        )
    return Pressure(x)


def test_clock():
    b = book([("bid_size", 50)] * 4)
    assert not b.at(T + timedelta(seconds=0.6), 100)["bid_pressure"]
    assert b.at(T + timedelta(seconds=0.8), 100)["bid_pressure"]
    assert not b.at(T + timedelta(seconds=0.9), 101)
    assert not b.at(T + timedelta(seconds=3), 100)


@pytest.mark.parametrize("side,price,size", [("ask", 1.02, 10), ("bid", 1, 50)])
@pytest.mark.parametrize("hits", [True, False])
def test_refill(side, price, size, hits):
    field = side + "_size"
    b = book(([("last", price if hits else 1.01), (field, 3), (field, size)]) * 2)
    s = b.at(T + timedelta(seconds=1), 100)
    assert s[side + "_reloads"] == 2
    assert s[side + "_absorption"] == hits


def test_wrong_contract():
    b = book([("bid_size", 70)])
    b.trial["tape"][-1]["con_id"] = 5
    assert not b.at(T + timedelta(seconds=0.6), 100)


def test_defence():
    x = trial([(15, 98, 99), (16, 85, None)])
    h = path(x)
    h[0]["signals"]["ask_pressure"] = True
    assert simulate(x, h, "context_switch")["bid"] == 98
    h[0]["signals"]["bid_absorption"] = True
    assert simulate(x, h, "context_switch")["bid"] == 85


@pytest.mark.parametrize("last,expected", [(130, 130), (111, 111)])
def test_runner(last, expected):
    x = trial([(1, 110, 111), (2, 120, 121), (3, last, None)])
    h = path(x)
    h[0]["signals"].update(bid_pressure=True, velocity_r_s=0.1)
    assert simulate(x, h, "bid_runner")["bid"] == expected
    assert simulate(x, h, "fixed_2R")["bid"] == 120


def test_atomic():
    import json

    b = book([])
    row = b.trial["tape"][-1]
    t = T + timedelta(seconds=1)
    row.update(
        field="paired_book",
        received_utc=t.isoformat(),
        value=json.dumps(
            dict(
                id=7,
                epoch=1,
                stream=4,
                symbol="X",
                con_id=3,
                sent=T.isoformat(),
                received=t.isoformat(),
                second=int(t.timestamp()),
                bid="1",
                ask="1.02",
                bid_size="100",
                ask_size="100",
            )
        ),
    )
    assert Pressure(b.trial).at(t, 100)["imbalance"] == 0
    b.trial["tape"].append(row.copy())
    assert not Pressure(b.trial).at(t, 100)
