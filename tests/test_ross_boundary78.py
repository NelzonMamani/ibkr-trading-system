from datetime import datetime, timezone
from test_ross_exit_metrics import score
from src.strategies.ross_momentum.native_delta import compare, sustained
from src.strategies.ross_momentum.volume_review import compare_phase_history
from src.strategies.ross_momentum.focus_activity import acceleration
import pytest


@pytest.mark.parametrize(
    "bars,expected",
    [
        (49, "NATIVE_HIGH"),
        (50, "WITHIN_RANGE"),
        (70, "WITHIN_RANGE"),
        (71, "NATIVE_LOW"),
    ],
)
def test_bracket(bars, expected):
    tape = [(59, 1, 0, 100), (61, 1, 0, 110), (119, 1, 0, 160), (121, 1, 0, 170)]
    activity = [dict(symbol="X", con_id=1, end=120, current=bars, previous=0)]

    def row():
        return compare({("X", 1): tape}, activity)["rows"][0]

    assert row()["offline_boundary_test"] == expected
    tape.pop()
    assert row()["offline_boundary_test"] == "UNBOUNDED"
    assert row()["native_delta"] == 60


def test_sustained():
    rows = [
        dict(
            symbol="X",
            con_id=1,
            end=i * 60,
            stream_generation="1:0",
            native_delta=11,
            bar_total=10,
        )
        for i in range(1, 6)
    ]
    assert sustained(rows)[0]["ratio"] == 1.1
    assert not sustained(rows + rows[:1])
    rows[3]["stream_generation"] = "1:1"
    assert not sustained(rows)


def test_liquidity():
    def t(s):
        return datetime.fromtimestamp(s, timezone.utc)

    samples = {i: (t(i + 5), 100 if i == 30 else 0) for i in range(0, 60, 5)}
    row = acceleration(samples, t(60))
    assert (row["idle_tail_s"], row["largest_bar_fraction"], row["latest_5s"]) == (
        25,
        1,
        0,
    )


def test_gap():
    row = score([(1, 99), (4, 84)])
    assert row["exit_after_gap"] and row["final_bid_drop_r"] == 1.5
    assert row["spread_cost_r"] == 0.1


def test_calendar_conflict():
    p = dict(
        symbol="X",
        con_id=1,
        phase_volume="10",
        closed_minutes=5,
        prior_dates=["20261001"],
    )
    data = [
        dict(
            day="2026-11-01",
            phase="PRE",
            evidence_class="NATURAL_READ_ONLY",
            mode="READ_ONLY",
            volume=dict(clock_basis="NOMINAL_NY_1600", points=[p, dict(p, prior_dates=["20261002"])]),
        )
    ]
    assert compare_phase_history(data)["CONFLICTING_PRIOR_CALENDARS"] == 2
