from datetime import timedelta
from test_ross_minute_revision import segment, stream, BASE
from test_ross_impulse_exits import trial
from src.strategies.ross_momentum.volume_review import (
    reconcile_minutes,
    revision_at,
    compare_phase_history,
)
from src.strategies.ross_momentum.impulse_exits import path, simulate
from tools.ross.print_review import audit
import io, csv, json
from zipfile import ZipFile


def test_revisions():
    c = reconcile_minutes([stream(), segment("80", 88), segment("90", 63)])["conflicts"][0]
    assert revision_at(c, BASE + timedelta(seconds=63))["state"] == "NOT_AVAILABLE"
    assert revision_at(c, BASE + timedelta(seconds=88))["state"] == "MISMATCH"
    assert revision_at(c, BASE + timedelta(seconds=89))["state"] == "MATCH"
    assert len(c["revision_timeline"]) == 2


def test_prior_order():
    data = [
        dict(
            day=f"2026-10-{i:02}",
            phase="PRE",
            evidence_class="NATURAL_READ_ONLY",
            mode="READ_ONLY",
            volume=dict(clock_basis="NOMINAL_NY_1600", points=[dict(symbol="X", con_id=1, closed_minutes=2, phase_volume="4")]),
        )
        for i in range(1, 22)
    ]
    pt = data[-1]["volume"]["points"][0]
    pt["prior_dates"] = [d["day"].replace("-", "") for d in data[:-1]]
    compare_phase_history(data[::-1])
    assert pt["matched_phase_ratio"] == "1"
    compare_phase_history(data + [dict(
        data[0],
        volume=dict(
            clock_basis="NOMINAL_NY_1600",
            points=[dict(pt, phase_volume="9")],
        ),
    )])
    assert pt["matched_phase_ratio"] is None


def test_defence():
    x = trial([(1, 98, 101), (2, 85, None)])
    h = path(x)
    f = h[0]["signals"]
    f.update(fresh_flow=True, red_fraction=0.8, volume_ratio_30s=2, velocity_r_s=-0.1, red_heavy=True)
    assert simulate(x, h, "flow_defence")["bid"] == 98
    f["fresh_flow"] = False
    assert simulate(x, h, "flow_defence")["bid"] == 85


def test_runner():
    x = trial([(1, 110, 111), (2, 120, 121), (3, 112, None)])
    h = path(x)
    h[0]["signals"].update(
        fresh_flow=True, red_fraction=0, green_fraction=0.8, volume_ratio_30s=2, accelerating=True
    )
    assert simulate(x, h, "flow_runner")["reason"] == "TIGHTER_STOP"
    h[0]["signals"]["bid_depleted"] = True
    assert simulate(x, h, "flow_runner")["target"] == 2


def test_journal():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        [
            "field",
            "connection_epoch",
            "received_utc",
            "value",
            "market_data_type",
            "broker_error",
            "feed_conflict",
        ]
    )
    w.writerow(
        [
            "rt_volume",
            1,
            BASE.isoformat(),
            json.dumps(dict(market_ms=int(BASE.timestamp() * 1000))),
            1,
            "",
            "",
        ]
    )
    w.writerow(
        ["rt_rejected", 1, BASE.isoformat(), json.dumps(dict(reason="EMPTY", sample="")), 1, "", ""]
    )
    m = dict(
        execution_allowed=False,
        connection_epoch=1,
        quote_events=2,
        quote_events_dropped=0,
        collector_build="7.5-pulse",
        pulse=dict(
            invalid_prints_since_connect=7,
            complete_tape=True,
            counts=dict(atomic_prints=1, rejected_EMPTY=1),
        ),
    )
    with ZipFile(io.BytesIO(), "w") as z:
        z.writestr("quote_events.csv", buf.getvalue())
        assert audit(z, m)["decode_rate"] == 0.5
        assert audit(z, dict(m, quote_events_dropped=1))["decode_rate"] is None
        assert audit(z, dict(m, collector_build="7.4-pulse"))["decode_rate"] is None


def test_real_bar_windows_exclude_late_or_idle():
    from test_ross_impulse_features import bar, now
    from src.strategies.ross_momentum.impulse_features import features

    bars = [bar(i, v=20 if i >= 6 else 10) for i in range(12)]
    f = features(bars, now(12), 5)
    assert f["fresh_flow"] and f["volume_ratio_30s"] == 2 and f["green_fraction"] == 1
    bars[-1]["received_utc"] = now(13).isoformat()
    assert "volume_ratio_30s" not in features(bars, now(12), 5)
    bars[-1] = bar(11, v=0)
    assert "volume_ratio_30s" not in features(bars, now(12), 5)


def test_future_market_prints_remain_ineligible_despite_small_clock_lead():
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow("connection_epoch field received_utc value market_data_type broker_error feed_conflict".split())
    for lead in [0, 100, 101, 250, 251, 500, 501]:
        writer.writerow([1, "rt_volume", "2026-12-23T00:00:00+00:00",
                         json.dumps(dict(market_ms=1797984000000 + lead)), 1, "", ""])
    raw = io.BytesIO()
    with ZipFile(raw, "w") as z:
        z.writestr("quote_events.csv", buf.getvalue())
    with ZipFile(raw) as z:
        result = audit(z, dict(execution_allowed=False, connection_epoch=1, quote_events=7,
                               quote_events_dropped=0, collector_build="7.6-pulse",
                               pulse=dict(counts={"atomic_prints": 7}, complete_tape=True,
                                          invalid_prints_since_connect=0)))
    assert result["counts"]["future"] == 6 and result["counts"]["fresh"] == 1
    clock = result["future_market_clock"]
    assert clock["maximum_us"] == 501000 and not clock["timestamps_adjusted"]
    assert clock["buckets"] == {"up_to_100ms": 1, "over_100_to_250ms": 2,
                                "over_250_to_500ms": 2, "over_500ms": 1}


def test_missing_time_matched_volume_is_grouped_by_contract_date_and_phase():
    from src.strategies.ross_momentum.volume_review import prior_minute_gaps
    point = dict(symbol="ABC", con_id=1, closed_minutes=15, phase_volume="42",
                 prior_dates=[f"202610{d:02}" for d in range(1, 21)])
    data = [dict(day="2026-10-22", phase="RTH", evidence_class="NATURAL_READ_ONLY", mode="READ_ONLY",
                 volume=dict(clock_basis="NOMINAL_NY_1600", points=[point, dict(point), dict(point, closed_minutes=20)]))]
    compare_phase_history(data)
    gaps = prior_minute_gaps(data)
    assert len(gaps["groups"]) == 20 and gaps["missing_intervals"] == 40
    assert gaps["groups"][0]["missing_closed_minutes"] == [15, 20]
    assert not gaps["execution_allowed"] and point["matched_phase_ratio"] is None
    data[0]["volume"]["clock_basis"] = "UNKNOWN"
    compare_phase_history(data)
    assert prior_minute_gaps(data)["groups"] == []
