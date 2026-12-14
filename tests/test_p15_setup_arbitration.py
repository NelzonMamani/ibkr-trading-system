from dataclasses import replace
from datetime import datetime, timedelta, timezone

from src.strategies.pairs_divergence_reversion.setup_replay import PairSetup, arbitrate_setups, opportunity_id

T = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
ONE = timedelta(hours=1)
S = PairSetup(1, 2, "LOG_RATIO", "SF_ZSCORE_EXTREME", "10_XL_MEASURED_MOVE",
              "LONG_LEFT_SHORT_RIGHT", (-2.4,), T-ONE, T, T, T+ONE)


def test_same_exposure_once_and_stable_across_reverse_labels():
    reverse = replace(S, left_con_id=2, right_con_id=1, direction="SHORT_LEFT_LONG_RIGHT")
    assert opportunity_id(S) == opportunity_id(reverse)
    assert arbitrate_setups((S, reverse, S), as_of=T) == (S,)


def test_opposing_signals_quarantined_other_pairs_eligible():
    other = replace(S, left_con_id=3)
    conflict = replace(S, direction="SHORT_LEFT_LONG_RIGHT")
    assert arbitrate_setups((S, other, conflict), as_of=T) == (other,)


def test_decision_is_causal_and_expires_at_close():
    assert arbitrate_setups((S,), as_of=T-ONE) == ()
    assert arbitrate_setups((S,), as_of=T+ONE) == ()
    assert arbitrate_setups((replace(S, assessed_at=None),), as_of=T) == ()
