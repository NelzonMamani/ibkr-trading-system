import pytest

from src.strategies.trend_following_classic.trend_signals import TREND_RULES, trend_transition


@pytest.mark.parametrize("method,periods", TREND_RULES.items())
@pytest.mark.parametrize("direction", [1, -1])
def test_fresh_transition_and_no_repeated_entries(method, periods, direction):
    # Regression on <= 2 non-flat rows also has an unambiguous slope.
    flat = [100.] * (2 * max(periods) + 10)
    path = flat + [100. + direction, 100. + 2 * direction]
    assert trend_transition(method, flat) == 0
    assert trend_transition(method, path[:-1]) == direction
    assert trend_transition(method, path) == 0


@pytest.mark.parametrize("method,periods", TREND_RULES.items())
def test_warmup_and_bad_evidence(method, periods):
    assert trend_transition(method, [1.] * max(periods)) == 0
    assert trend_transition(method, [2.] * 510 + [float("nan")]) == 0
    assert trend_transition(method, [1.] * 10, [False]) == 0


def test_mixed_momentum_horizons_stay_neutral():
    assert trend_transition("MULTI_HORIZON_MOMENTUM", [5, 6, 12, 7, 8], (1, 2, 3)) == 0


def test_macd_warms_up_signal_line_separately_and_accepts_shorter_signal_period():
    assert trend_transition("MACD_SIGNAL", [5, 5, 5, 6], (2, 3, 2)) == 0
    assert trend_transition("MACD_SIGNAL", [5, 5, 5, 5, 6], (2, 3, 2)) == 1
    assert trend_transition("MACD_SIGNAL", [5] * 10 + [6], (3, 2, 2)) == 0


@pytest.mark.parametrize("method", ["PRICE_SMA", "PRICE_EMA"])
def test_refuses_unrepresentable_close(method):
    assert trend_transition(method, [100., 100., 100., 10**400], (2,)) == 0


@pytest.mark.parametrize("method", ["PRICE_SMA", "PRICE_EMA"])
def test_finite_closes_keep_transition_when_sum_exceeds_float_range(method):
    control = trend_transition(method, [100., 100., 100., 130.], (2,))
    assert control == 1
    assert trend_transition(method, [1e308, 1e308, 1e308, 1.3e308], (2,)) == control
