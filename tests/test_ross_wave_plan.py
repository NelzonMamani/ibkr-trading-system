from datetime import timedelta
import pytest
from test_ross_impulse_features import now, bar
from src.strategies.ross_momentum import wave_plan as w


def trial(points=()):
    return dict(
        symbol="A",
        con_id=2,
        epoch=1,
        ask=111,
        stop=101,
        spread=1,
        entry=now(10).isoformat(),
        bids=[((now(10) + timedelta(seconds=t)).isoformat(), bid, offer) for t, bid, offer in points],
        bars=[bar(i) for i in range(40)],
    )


def test_no_future():
    x = trial()
    p = w.proposal(x, 10)
    assert p["forecast"]["delta_cents"]["impulse"] == pytest.approx(2)
    assert w.trade_label(x, p)["actual"] == 2
    x["bars"][11]["volume"] = "0"
    assert w.proposal(x, 10) == p
    assert w.trade_label(x, p) is None
    x["bars"][9]["symbol"] = "B"
    x["bars"][8]["symbol"] = "B"
    assert w.proposal(x, 10)["state"] == "NO_HISTORY"


def test_horizon():
    x = trial([(i, 110 + i, 111 + i) for i in range(1, 11)])
    p = w.proposal(x, 10)
    assert w.score(x, p)["actual"] == 10
    x["bids"] = x["bids"][2:]
    assert w.score(x, p) is None


@pytest.mark.parametrize("end,state", [(132, "TARGET"), (118, "STOP")])
def test_reclaim(monkeypatch, end, state):
    def strong(*args):
        return dict(depth=4, danger=False, delta_cents=dict(impulse=10), expected_bid=132)

    monkeypatch.setattr(w, "scenarios", strong)
    e = dict(reason="TARGET", continuous=True, age=1, bid=132)
    x = trial([(1, 132, 132), (2, 121, 122), (3, 122, 123), (4, 123, 124), (5, end, None)])
    x["stop"] = 99
    r = w.retry(x, e)
    assert r["state"] == state
    assert r["plan"]["stop"] == 120 and r["plan"]["entry"] == 124
    x["bids"][3] = (x["bids"][3][0], 123, None)
    assert not w.retry(x, e).get("plan")
    assert w.retry(x, dict(e, continuous=False))["state"] == "NO_ELIGIBLE_EXIT"


def test_extension():
    from test_ross_level1_pressure import book, T

    x = book([("bid", 0.99), ("bid", 0.98)]).trial
    x.update(entry=T.isoformat(), bids=[((T + timedelta(seconds=0.4)).isoformat(), 99, None)])
    assert w.followup(x)["bids"][-1][1] == 98 and len(x["bids"]) == 1
    x["tape"][-1]["feed_conflict"] = "True"
    assert len(w.followup(x)["bids"]) == 1


def test_first_touch_priority():
    p = dict(state="PLAN", stop=101, target=120, forecast=dict(horizon=10))
    x = trial([(1, 99, None), (2, 124, 125)])
    assert w.observe(x, p, detail=True) == "STOP"
    x = trial([(1, 120, 121), (2, 99, None)])
    assert w.observe(x, p, detail=True) == dict(reason="TARGET", age=1, bid=120, continuous=True)
    assert w.observe(trial([(3, 120, 121)]), p) == "GAP"


def test_retry_rechecks_original_path_before_reclaim():
    e = dict(reason="TARGET", continuous=True, age=4, bid=132)
    for prefix in ([], [(2, 99, None)], [(1, 120, None), (1, 119, None), (2, 120, None)]):
        x = trial(prefix + [(4, 132, 133)])
        assert w.retry(x, e)["state"] == "NO_ELIGIBLE_EXIT"
    x = trial([(2, 120, None), (4, 132, 133)])
    assert w.retry(dict(x, sim_rebindings=[{}]), e)["state"] == "NO_ELIGIBLE_EXIT"
