import pytest
from src.strategies.cross_sectional_relative_strength_rotation.volume_momentum import volume_momentum_score


def test_identical_prices_separate_by_participation():
    prices = [100+i+(3 if i%2 else 0) for i in range(64)]
    strong = [200 if i%2 else 100 for i in range(64)]
    weak = [100 if i%2 else 200 for i in range(64)]
    assert volume_momentum_score(prices,strong) == pytest.approx((prices[-1]/100-1)/3)
    assert volume_momentum_score(prices,weak) == 0
    assert volume_momentum_score(prices,[v*10 for v in strong]) == volume_momentum_score(prices,strong)
    assert volume_momentum_score(list(reversed(prices)),strong) == 0


@pytest.mark.parametrize("volume", [[1]*63,[1]*63+[None],[1]*63+[float("inf")],[0]*64])
def test_bad_liquidity_or_alignment(volume):
    assert volume_momentum_score(list(range(1,65)),volume) is None
