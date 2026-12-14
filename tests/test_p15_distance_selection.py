from dataclasses import replace
from datetime import timedelta

from src.strategies.pairs_divergence_reversion.distance_selection import FormationLeg, rank_distance_universe
from test_pair_spread_reentry_research import paired_daily_closes
from test_opening_drive_strategy_modes import measured_opening


def test_rank_unique_and_deterministic(paired_daily_closes):
    pair, now = paired_daily_closes
    left, right = [FormationLeg(leg.candidate, leg.formation) for leg in (pair.left, pair.right)]
    clone = replace(left.formation.contract_identity, symbol="TWIN", con_id=99)
    twin = FormationLeg(replace(left.candidate, symbol="TWIN", con_id=99),
                        replace(left.formation, contract_identity=clone, dispatched_contract_identity=clone,
                                request_id=998))
    ranked = rank_distance_universe([right, twin, left], as_of=now, minimum_sessions=3)
    assert ranked == rank_distance_universe([left, right, twin], as_of=now, minimum_sessions=3)
    assert [(p.left_con_id, p.right_con_id) for p in ranked] == [(42, 99), (42, 73), (73, 99)]
    assert ranked[0].squared_distance == 0


def test_duplicate_and_future_receipts_rejected(paired_daily_closes):
    pair, now = paired_daily_closes
    left, right = [FormationLeg(leg.candidate, leg.formation) for leg in (pair.left, pair.right)]
    assert rank_distance_universe([left, left, right], as_of=now, minimum_sessions=3) == ()
    future = replace(right, formation=replace(right.formation,
                                             completed_at_utc=(now+timedelta(seconds=1)).isoformat()))
    assert rank_distance_universe([left, future], as_of=now, minimum_sessions=3) == ()
    assert rank_distance_universe([left, right], as_of=now) == ()
