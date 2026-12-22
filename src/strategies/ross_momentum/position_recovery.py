"""Offline, account-wide P01 inventory review. Input is a trusted SIM checkpoint.

Use the existing atomic reconciliation implementation. No restored account,
risk budget, retry authorization or order intent leaves this function.
"""

from datetime import timedelta
from .three_engine_replay import ActiveTrading, ExitRecovery, Snapshot, Selection, _utc


class _InventoryAudit(ActiveTrading):
    def _recover_risk(self, state):
        # Never mutate the caller's risk service or make this an entry-capable session.
        self.recovery_only = self.require_exit_receipts = True
        self.resume_after_exits = False


def review_recovery(checkpoint, observations, *, as_of, max_age):
    """Review one batch of (root key, observed time, Snapshot | ExitRecovery).

    Explicit timestamps cover non-exiting positions too. Use a sequence, not a
    mapping, to avoid silently overwriting two competing receipts for one root.
    max_age is the caller's maximum acceptable receipt age as a timedelta.
    """
    if not isinstance(max_age, timedelta) or max_age < timedelta(0):
        raise ValueError("invalid receipt age budget")
    now = _utc(as_of)
    base = dict(scope="SIM_INVENTORY_ONLY", risk_verified=False, order_authority=False)

    def blocked(reason):
        return dict(base, state="BLOCKED", reason=reason, positions=[])

    try:
        _, trades, _, _, metadata = checkpoint
        floor = _utc(metadata["clock"])
        if floor >= now:
            return blocked("INVALID_CHECKPOINT_CLOCK")
        batch = {}
        ids = set()
        for key, stamp, evidence in observations:
            if key in batch:
                return blocked("DUPLICATE_ROOT")
            observed = _utc(stamp)
            if observed <= floor or observed > now or now - observed > max_age:
                return blocked("OUT_OF_WINDOW")
            if type(evidence) is ExitRecovery:
                if _utc(evidence.observed_at) != observed:
                    return blocked("RECEIPT_CLOCK_MISMATCH")
                snap = evidence.receipt.snapshot
            else:
                snap = evidence
            if type(snap) is not Snapshot or type(snap.executions) is not dict:
                return blocked("INVALID_INVENTORY")
            if ids.intersection(snap.executions):
                return blocked("SHARED_EXECUTION")
            ids.update(snap.executions)
            batch[key] = evidence
        if set(batch) != {k for k, t in trades.items() if not t.closed}:
            return blocked("UNMATCHED_ROOTS")
        restored = _InventoryAudit.resume_owned(Selection(), None, checkpoint, batch)
        rows = []
        for key in sorted(batch, key=repr):
            t = restored.trades[key]
            ev = batch[key]
            working = ev.receipt.working_exit if type(ev) is ExitRecovery else 0
            rows.append(
                dict(
                    symbol=t.plan.stock.symbol,
                    con_id=t.plan.stock.con_id,
                    occurrence=t.plan.occurrence,
                    owned=t.owned,
                    pending_entry=t.pending,
                    working_stop=t.covered,
                    working_exit=working,
                    without_stop=t.owned - t.covered,
                    exit_phase=t.exit_phase,
                    exit_revision=t.exit_revision,
                    exit_attempt=t.exit_attempt,
                    closed=t.closed,
                    new_executions=len(t.fills) - len(trades[key].fills),
                )
            )
        return dict(
            base,
            state="INVENTORY_RECONCILED",
            positions=rows,
            flat=all(row["closed"] for row in rows),
            shares_without_stop=sum(row["without_stop"] for row in rows),
        )
    except (AttributeError, ValueError, TypeError, KeyError, OverflowError, IndexError):
        return blocked("INVALID_OR_CONFLICTING_RECEIPT")
