from test_ross_impulse_exits import outcome, trial, path
from src.strategies.ross_momentum.native_delta import triangulate
from src.strategies.ross_momentum.volume_review import reconcile_minutes
from test_ross_minute_revision import stream, segment, START


def test_decay_no_future():
    ticks = [(0.1, 104, 105), (0.2, 103, 104), (0.3, 102, 103), (1, 101, 105)]
    x = trial(ticks)
    h = path(x)
    assert h == path(trial(ticks + [(2, 80, None)]))[:4]
    assert outcome(ticks[:3], "liquidity_decay")["state"] == "CENSORED"
    assert outcome(ticks, "liquidity_decay")["reason"] == "LIQUIDITY_DECAY"


def test_lock_next_bid():
    ticks = [(0.1, 109, None), (0.2, 107, 111), (0.3, 102, None)]
    r = outcome(ticks, "liquidity_decay")
    assert r["stop"] == 103 and r["bid"] == 102 and r["reason"] == "TIGHTER_STOP"


def test_recovery():
    rule = "liquidity_recovery"
    assert outcome([(1, 99, None), (8, 94, None)], rule)["reason"] == "WEAK_RECOVERY"
    assert outcome([(1, 99, None), (8, 85, None)], rule)["reason"] == "STOP"
    assert outcome([(1, 99, None)], rule)["state"] == "CENSORED"
    assert outcome([(1, 99, None), (8, 101, None)], rule)["state"] == "CENSORED"


def test_sources():
    s = stream()
    a = s["activity"][0]
    row = dict(
        symbol=a["symbol"],
        con_id=a["con_id"],
        end=START + 60,
        native_delta=70,
        bar_total=a["current"] + a["previous"],
    )
    s["native_volume_delta"] = dict(rows=[row, row])
    inputs = [s, segment(str(row["bar_total"]), 80)]
    assert triangulate(inputs, reconcile_minutes(inputs))["counts"] == {"bars_only": 1}
    inputs.append(segment("70", 90))
    assert triangulate(inputs, reconcile_minutes(inputs))["counts"] == {"conflict": 1}


def test_phase_gap_audit():
    from src.strategies.ross_momentum.volume_review import compare_phase_history

    points = [
        dict(symbol="X", con_id=1, closed_minutes=1, phase_volume="2")
        for _ in range(21)
    ]
    data = [
        dict(
            day=f"2026-10-{i:02}", phase="RTH",
            evidence_class="NATURAL_READ_ONLY", mode="READ_ONLY",
            volume=dict(clock_basis="NOMINAL_NY_1600", points=[p]),
        )
        for i, p in enumerate(points, 1)
    ]
    now = points[-1]
    now["prior_dates"] = [d["day"].replace("-", "") for d in data[:-1]]
    compare_phase_history(data[1:])
    assert (
        now["missing_phase_dates"] == ["20261001"]
        and now["matched_phase_ratio"] is None
    )
    points[0]["phase_volume"] = "-1"
    assert compare_phase_history(data)["INVALID_PHASE_VOLUME"] == 1
    assert now["matched_phase_ratio"] is None


def test_confirmed_decay_requires_independent_observations():
    rule = "confirmed_decay_trail"
    path1 = [(0.1, 102, 103), (0.5, 101, 106), (1, 100, 105)]
    assert outcome(path1, rule)["reason"] == "REPEATED_BOOK_DECAY"
    assert outcome(path1[:2], rule)["state"] == "CENSORED"
    assert outcome(path1[:2] + [(3, 100, 105)], rule)["state"] == "CENSORED"
    assert outcome(path1[:2] + [(1, 88, 105)], rule)["reason"] == "STOP"


def test_confirmed_decay_trail_never_lowers_or_reprices():
    rule = "confirmed_decay_trail"
    points = [(1, 113, 114), (1.5, 111, 116)]
    assert outcome(points, rule)["stop"] == 108
    r = outcome(points + [(2, 107, None)], rule)
    assert r["stop"] == 108 and r["bid"] == 107 and r["reason"] == "TIGHTER_STOP"


def test_microburst_is_not_persistent_book_decay():
    points = [(1, 102, 103), (1.1, 101, 106), (1.100154, 100, 105)]
    assert outcome(points, "confirmed_decay_trail")["state"] == "CENSORED"
    assert outcome(points + [(1.101, 89, None)], "confirmed_decay_trail")["reason"] == "STOP"
