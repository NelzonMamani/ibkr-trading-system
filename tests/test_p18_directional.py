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
