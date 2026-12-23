from src.strategies.ross_momentum.native_delta import compare, breakdown
from src.strategies.ross_momentum.exit_metrics import delayed_marks
import pytest


def run(a, b):
    return compare({("X", 1): [a, b]}, [dict(symbol="X", con_id=1, end=120, previous=20, current=30)])


def test_no_future_and_no_false_zero():
    assert run((58, 1, 0, 200), (120, 1, 0, 250))["counts"] == {"NO_FRESH_ENDPOINTS": 1}
    assert run((57, 1, 0, 200), (119, 1, 0, 250))["rows"] == []
    assert compare(None, [])["status"] == "INCOMPLETE_TAPE"


@pytest.mark.parametrize("stream,generation", [(1, 1), (2, 0)])
def test_no_join_after_reset(stream, generation):
    assert run((59, 1, 0, 200), (119, stream, generation, 250))["counts"] == {"DISCONTINUITY": 1}


def test_unit_cannot_be_inferred():
    r = run((59, 1, 0, 200), (119, 1, 0, 5200))
    assert r["counts"] == {"NATIVE_100X": 1}
    (line,) = breakdown([dict(day="a", phase="PRE", native_volume_delta=r)])
    assert line["within_2s"]["median_ratio"] == 100 and line["within_250ms"]["n"] == 0
    assert line["unit_verified"] is False


def test_reaction_delay():
    r = delayed_marks([(1.1, 299), (1.25, 292), (1.51, 290), (2.26, 315)], 1, 294, 2)
    assert r["250"]["change_r"] == -1 and r["500"]["change_r"] == -2
    assert "1000" not in r
    assert not delayed_marks([(1.25, 292), (1.25, 296)], 1, 294, 2)
    assert not delayed_marks([(9, 292)], 1, 294, 2)
