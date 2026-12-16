from types import SimpleNamespace
import pytest
from src.strategies.trend_following_classic.trend_directional import METHODS, detect


def bars(prices):
    return [SimpleNamespace(high=p+1, low=p-1, close=p) for p in prices]


@pytest.mark.parametrize('method', sorted(METHODS))
def test_requires_history_and_rejects_flat(method):
    assert not detect(method, bars([20]*4))
    assert not detect(method, bars([20]*100))


@pytest.mark.parametrize('method', sorted(METHODS))
def test_identifies_fresh_transition(method):
    data = bars([20]*82 + list(range(21,51)) + list(range(50,36,-1)) + list(range(38,70)))
    hits = [i for i in range(2,len(data)+1) if detect(method,data[:i])]
    assert hits
    assert all(b-a > 1 for a,b in zip(hits,hits[1:]))


def test_cloud_uses_displaced_spans():
    data = bars([30]*53 + [45]*24 + [29, 32])
    assert detect("ICHIMOKU_CLOUD_BREAK",data)


def _scale_bars(rows, scale):
    return [SimpleNamespace(high=row.high * scale, low=row.low * scale, close=row.close * scale)
            for row in rows]


def test_displaced_cloud_still_breaks_at_large_finite_prices():
    data = bars([30] * 53 + [45] * 24 + [29, 32])
    assert detect("ICHIMOKU_CLOUD_BREAK", _scale_bars(data, 3.5e306))


def test_tenkan_kijun_keeps_crossover_at_large_finite_prices():
    data = bars([20] * 82 + list(range(21, 51)) + list(range(50, 36, -1)) + list(range(38, 70)))
    crossover = data[:137]
    assert detect("ICHIMOKU_TENKAN_KIJUN", crossover)
    assert detect("ICHIMOKU_TENKAN_KIJUN", _scale_bars(crossover, 2.5e306))


def test_dmi_adx_keeps_transitions_at_large_finite_prices():
    data = bars([20] * 82 + list(range(21, 51)) + list(range(50, 36, -1)) + list(range(38, 70)))

    def transitions(rows):
        return [end for end in range(2, len(rows) + 1) if detect("DMI_ADX_TREND", rows[:end])]

    assert transitions(data) == [86, 130]
    assert transitions(_scale_bars(data, 2.0 ** 1017)) == [86, 130]
