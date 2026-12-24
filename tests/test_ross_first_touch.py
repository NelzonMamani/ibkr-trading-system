from datetime import datetime, timedelta, timezone

from tools.ross.first_touch import FirstTouch
from tools.ross.quote_readiness import readiness


T = datetime(2026,12,23,15,tzinfo=timezone.utc)


def test_early_results_survive_but_gap_hides_later_touch():
    study = FirstTouch(T, 100, 95)
    study.bid(T+timedelta(seconds=1), 105)
    study.bid(T+timedelta(seconds=3.01), 115)
    study.bid(T+timedelta(seconds=4), 94)
    for row in study.snapshot()["horizons"].values():
        assert [row[k]["state"] for k in ("1","2","3")] == ["TARGET","GAPPED","GAPPED"]


def test_fixed_two_does_not_end_three():
    study = FirstTouch(T, 100, 95)
    study.bid(T+timedelta(seconds=1), 110)
    study.bid(T+timedelta(seconds=1.1), 94)
    assert [v["state"] for v in study.snapshot()["horizons"]["10"].values()] == ["TARGET","TARGET","STOP"]


def test_separate_timeout_and_censoring():
    study = FirstTouch(T, 100, 95)
    for i in range(1,11):
        study.bid(T+timedelta(seconds=i), 101)
    study.bid(T+timedelta(seconds=11), 106)
    rows = study.snapshot()["horizons"]
    assert rows["10"]["1"]["state"] == "NO_TOUCH"
    assert rows["30"]["1"]["state"] == "TARGET"
    assert rows["30"]["2"]["state"] == "CENSORED"


def test_readiness_keeps_pre_signal_values_separate():
    def tick(t, field, tick_type, value, request=3):
        at = T+timedelta(seconds=t)
        return (0, at, dict(symbol="AAA",con_id=42,epoch=2,request=request,continuous=True,
                field=field,tick_type=tick_type,value=value,feed=1,confirmed=True,
                feed_at=(T-timedelta(seconds=5)).isoformat(),received_at=at.isoformat()))
    rows = [tick(-.5,"ask",2,10),tick(.1,"bid",1,9.9),tick(.2,"ask",2,10,4),
            tick(.3,"market_timestamp",45,(T-timedelta(seconds=3)).isoformat()),tick(3,"ask",2,10)]
    state = readiness({"symbol":"AAA"}, T, dict(contracts={"AAA":42},
                      streams={"AAA":dict(con_id=42,epoch=2,request=3)}), rows)
    assert state["age_at_signal_s"] == {"ask":.5}
    assert state["first_update_s"] == {"bid":.1,"ask":3}
    assert state["missing_at_two_s"] == ["ask","market_timestamp"]
