from dataclasses import replace
from datetime import datetime, timedelta, timezone
from math import isfinite

import pytest

from src.strategies.cross_sectional_relative_strength_rotation.group_rotation import Classification, group_rotation


T = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
SCORES = {1: .6, 2: .4, 3: .2, 4: .1, 5: .8, 6: -.6, 7: .25, 8: .15}
ROWS = tuple(Classification(cid, "A" if cid < 5 else "B", "X" if cid in {1,2,5,6} else "Y",
                            T-timedelta(days=1), T-timedelta(days=2)) for cid in SCORES)


def run(method, rows=ROWS, **kwargs):
    return group_rotation(method, SCORES, rows, as_of=T, **kwargs)


@pytest.mark.parametrize("method, expected", [
    ("SECTOR_ROTATION", [1,2,3,4]), ("INDUSTRY_ROTATION", [1,2]),
    ("SECTOR_NEUTRAL_LEADERS", [1,5]), ("HIERARCHICAL_ROTATION", [1]),
])
def test_distinct_portfolios(method, expected):
    result = run(method)
    assert [p.con_id for p in result] == expected
    assert sum(p.target_weight for p in result) == pytest.approx(1)


def test_weights_and_complete_group():
    result = run("SECTOR_NEUTRAL_LEADERS", sector_weights={"A": .7, "B": .3})
    assert [p.target_weight for p in result] == [.7,.3]
    assert not run("SECTOR_NEUTRAL_LEADERS", sector_weights={"A": 1})
    assert not run("HIERARCHICAL_ROTATION", names_per_group=3)


@pytest.mark.parametrize("rows", [ROWS[:-1],ROWS+ROWS[:1],(replace(ROWS[0],known_at=T+timedelta(days=1)),)+ROWS[1:],
                                  (replace(ROWS[0],effective_until=T),)+ROWS[1:]])
def test_point_in_time_complete_unique_classification(rows):
    assert not run("SECTOR_ROTATION", rows)


def test_etf_proxy_rotation():
    from src.strategies.cross_sectional_relative_strength_rotation.group_rotation import ETFProxy, proxy_rotation
    a = ETFProxy(1, "A", "", "TECH", "SECTOR", 1, T, T)
    b = replace(a, con_id=2, sector="B", benchmark="ENERGY")
    scores = {1:.1, 2:.3}
    def picks(proxies, method="SECTOR_ETF_ROTATION"):
        return proxy_rotation(method, scores, proxies, as_of=T)
    assert [p.con_id for p in picks((a,b))] == [2]
    assert not picks((a, replace(b, sector="A")))
    assert not picks((a, replace(b, benchmark="TECH")))
    assert not picks((a, replace(b, exposure_multiple=-1)))
    assert not picks((a, replace(b, effective_until=T)))
    industries = [replace(p, category="INDUSTRY", sector="A", industry=p.benchmark) for p in (a,b)]
    assert [p.con_id for p in picks(industries, "INDUSTRY_ETF_ROTATION")] == [2]


@pytest.mark.parametrize(("method", "contracts"), [
    ("SECTOR_ROTATION", [1, 2, 3, 4]),
    ("INDUSTRY_ROTATION", [1, 2]),
    ("SECTOR_NEUTRAL_LEADERS", [1, 5]),
    ("HIERARCHICAL_ROTATION", [1]),
])
def test_large_finite_scores_preserve_group_ranking(method, contracts):
    scores = {**SCORES, 1: 1e308, 2: 1e308}
    picks = group_rotation(method, scores, ROWS, as_of=T)

    assert [pick.con_id for pick in picks] == contracts
    assert all(isfinite(pick.group_score) for pick in picks)
    assert picks[0].group_score == (5e307 if method.startswith("SECTOR") else 1e308)
    assert sum(pick.target_weight for pick in picks) == pytest.approx(1)


def test_unrepresentable_scores_and_sector_weights_refuse_the_cohort():
    assert not group_rotation("SECTOR_ROTATION", {**SCORES, 1: 10**400}, ROWS, as_of=T)
    assert not run("SECTOR_NEUTRAL_LEADERS", sector_weights={"A": 10**400, "B": .3})
    assert not run("SECTOR_NEUTRAL_LEADERS", sector_weights={"A": 10**308, "B": 10**308})


def test_proxy_rotation_rejects_an_unrepresentable_score():
    from src.strategies.cross_sectional_relative_strength_rotation.group_rotation import ETFProxy, proxy_rotation

    first = ETFProxy(1, "A", "", "TECH", "SECTOR", 1, T, T)
    second = replace(first, con_id=2, sector="B", benchmark="ENERGY")
    assert not proxy_rotation("SECTOR_ETF_ROTATION", {1: 10**400, 2: .3}, (first, second), as_of=T)
