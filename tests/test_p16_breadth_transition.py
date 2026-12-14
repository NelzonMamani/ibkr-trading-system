import pytest

from src.strategies.cross_sectional_relative_strength_rotation.breadth_transition import breadth_transition


@pytest.mark.parametrize("panel,signal", [
    ([[1,2,3], [2,1,2]], "BREADTH_RECOVERY"),
    ([[1,2,3], [1,2,1]], "BREADTH_DETERIORATION"),
    ([[1,2,3], [1,2,3]], "UNCHANGED"),
])
def test_breadth_changes_only_on_crossing(panel, signal):
    assert breadth_transition(panel, window=2).signal == signal


def test_incomplete_or_invalid_observations():
    assert breadth_transition([[1,2,3], [1,2]], window=2) is None
    assert breadth_transition([[1,2,3], [1,2,float("nan")]], window=2) is None
