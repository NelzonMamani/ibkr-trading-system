"""Admit measured statistical opportunities to a durable offline pair journal."""
from dataclasses import dataclass
from datetime import datetime

from .paired_replay import LegQuote, ShortLocate
from .portfolio_risk import PairAdmission, PairBudget, plan_pair
from .setup_replay import PairSetup, arbitrate_setups, assess_pair_setup, opportunity_id


@dataclass(frozen=True)
class EntryInputs:
    left: LegQuote
    right: LegQuote
    locate: ShortLocate
    right_units_per_left: float | None = None
    fee_per_share: float = 0.0


@dataclass(frozen=True)
class ManagedDecision:
    opportunity: str
    setup: PairSetup
    admission: PairAdmission


def admit_replay_batch(requests, *, as_of: datetime, inputs, budget: PairBudget, journal):
    """Measure and arbitrate a snapshot, then size and reserve each winner atomically.

    Key inputs by the ordered (left conId, right conId). A new decision reserves
    target quantities only. Confirmed simulated fills feed the journal separately.
    """
    setups = (assess_pair_setup(request, assessed_at=as_of) for request in requests)
    decisions = []
    for setup in arbitrate_setups(setups, as_of=as_of):
        key = opportunity_id(setup)
        entry = inputs.get((setup.left_con_id, setup.right_con_id))
        if (not isinstance(entry, EntryInputs) or not isinstance(entry.locate, ShortLocate)
                or not isinstance(entry.locate.valid_until, datetime)
                or entry.locate.valid_until.utcoffset() is None):
            result = PairAdmission("MISSING_ENTRY_RECEIPTS")
        else:
            def size(active):
                return plan_pair(setup, entry.left, entry.right, as_of=as_of, locate=entry.locate,
                                 fee_per_share=entry.fee_per_share, budget=budget, reservations=active,
                                 right_units_per_left=entry.right_units_per_left)

            result = journal.admit(key, size, entry_deadline=min(setup.valid_until, entry.locate.valid_until))
        decisions.append(ManagedDecision(key, setup, result))
    return tuple(decisions)
