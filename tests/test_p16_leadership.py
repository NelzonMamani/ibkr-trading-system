from datetime import datetime, timedelta, timezone
from dataclasses import replace
import pytest
from src.strategies.cross_sectional_relative_strength_rotation.leadership import (
    RankedSnapshot, leadership_changes,
)


T = datetime(2026, 12, 1, tzinfo=timezone.utc)
A = RankedSnapshot("raw", T, ((1, 0), (2, 1), (3, 2), (4, 3), (5, 4)))
B = RankedSnapshot("raw", T + timedelta(days=1), ((1, 3), (2, 0), (3, 1), (4, 2), (5, 4)))


def test_transitions():
    changes = {row.con_id: row.signals for row in leadership_changes(A, B, as_of=B.observed, leader_cutoff=.75)}
    assert changes[1] == ("NEW_LEADER", "RANK_IMPROVEMENT")
    assert changes[4] == ("RANK_DETERIORATION", "LEADER_EXIT")
    assert changes[5] == ("PERSISTENT_LEADER",)


def test_ties_share_rank_without_identifier_bias():
    tied = replace(B, scores=tuple((cid, 1) for cid, _ in B.scores))
    assert {row.current_percentile for row in leadership_changes(A, tied, as_of=B.observed)} == {.5}


@pytest.mark.parametrize("bad", [replace(B, scores=B.scores[:-1]), replace(B, method="changed"),
                                 replace(B, observed=T), replace(B, observed=B.observed+timedelta(days=1))])
def test_incomparable_snapshots(bad):
    with pytest.raises(ValueError):
        leadership_changes(A, bad, as_of=B.observed)
