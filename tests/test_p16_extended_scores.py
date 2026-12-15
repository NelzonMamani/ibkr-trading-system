from math import exp
import pytest
from src.strategies.cross_sectional_relative_strength_rotation.extended_scores import extended_score


def compound(moves):
    prices = [100.]
    for move in moves:
        prices.append(prices[-1] * exp(move))
    return prices


def test_high_uses_completed_highs_and_validates_geometry():
    xs = [100.]*252
    assert extended_score("HIGH_52W_PROXIMITY", xs, highs=[125.]+xs[1:]) == .8
    for highs in (None, xs[1:], [99.]+xs[1:]):
        assert extended_score("HIGH_52W_PROXIMITY", xs, highs=highs) is None


def test_continuous_winner_and_skip_month():
    smooth = compound([.001]*231+[-.05]*21)
    jump = compound([.231]+[0]*251)
    assert extended_score("FROG_IN_PAN", smooth) == 1
    assert extended_score("FROG_IN_PAN", jump) == pytest.approx(1/231)
    assert extended_score("FROG_IN_PAN", compound([-.001]*252)) is None


def test_residual_fits_only_early_window_scores_next_and_skips_final():
    market_moves = [.003 if i%2 else -.002 for i in range(252)]
    stock_moves = [m*2 + .0003 + (.001*(i%3) if 168<=i<231 else 0)
                   for i,m in enumerate(market_moves)]
    stock, market = compound(stock_moves), compound(market_moves)
    score = extended_score("MARKET_RESIDUAL_MOMENTUM", stock, benchmark_closes=market)
    assert 1 < score < 2
    assert extended_score("MARKET_RESIDUAL_MOMENTUM",stock[:-21]+[1.]*21,
                          benchmark_closes=market) == score
    assert extended_score("MARKET_RESIDUAL_MOMENTUM",stock,benchmark_closes=[1.]*253) is None


def test_acceleration_requires_positive_recent_quarter():
    assert extended_score("MOMENTUM_ACCELERATION",compound([.001]*63+[.002]*63)) == pytest.approx(.063)
    assert extended_score("MOMENTUM_ACCELERATION",compound([.001]*63+[-.001]*63)) is None


def test_relative_high_requires_new_break_even_when_both_assets_rise():
    base = [100.]*65
    assert extended_score("RS_LINE_BREAKOUT", base[:-1]+[105], benchmark_closes=base) > 0
    assert extended_score("RS_LINE_BREAKOUT", base[:-2]+[102,105], benchmark_closes=base) is None
    assert extended_score("RS_LINE_BREAKOUT", base[:-1]+[105], benchmark_closes=base[:-1]+[110]) is None


def test_relative_ma_reclaim_requires_yesterday_below():
    base = [100.]*51
    assert extended_score("RS_LINE_RECLAIM", base[:-2]+[98,101], benchmark_closes=base) > 0
    assert extended_score("RS_LINE_RECLAIM", base[:-2]+[101,105], benchmark_closes=base) is None


def test_regime_filters_cash_trend_and_full_universe():
    from src.strategies.cross_sectional_relative_strength_rotation.regime import allow_regime
    up, down = [100.]*199+[105], [100.]*199+[95]
    assert allow_regime("MARKET_TREND_200",closes=None,benchmark_closes=up)
    assert not allow_regime("MARKET_TREND_200",closes=None,benchmark_closes=down)
    assert allow_regime("BREADTH_200",closes=None,universe_closes=[up,down,up])
    assert not allow_regime("BREADTH_200",closes=None,universe_closes=[up,down])
    assert not allow_regime("BREADTH_200",closes=None,universe_closes=[up,up,[]])
    prices = [100.]*231+[104.]*22
    assert allow_regime("DUAL_CASH_12_1",closes=prices,cash_closes=[100.]*253)
    assert not allow_regime("DUAL_CASH_12_1",closes=prices,cash_closes=[100.]*231+[106.]*22)


@pytest.mark.parametrize("field", ["close", "high"])
def test_high_proximity_refuses_prices_outside_float_range(field):
    closes = [100.] * 252
    highs = [125.] + closes[1:]
    prices = closes if field == "close" else highs
    prices[0] = 10**400

    assert extended_score("HIGH_52W_PROXIMITY", closes, highs=highs) is None


def test_relative_strength_refuses_benchmark_outside_float_range():
    benchmark = [100.] * 65
    closes = benchmark[:-1] + [105.]
    benchmark[0] = 10**400

    assert extended_score("RS_LINE_BREAKOUT", closes, benchmark_closes=benchmark) is None


def test_regime_refuses_benchmark_outside_float_range():
    from src.strategies.cross_sectional_relative_strength_rotation.regime import allow_regime

    benchmark = [100.] * 199 + [105.]
    benchmark[0] = 10**400

    assert not allow_regime("MARKET_TREND_200", closes=None, benchmark_closes=benchmark)
