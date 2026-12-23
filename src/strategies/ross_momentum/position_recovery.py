"""Offline, account-wide P01 inventory review. Input is a trusted SIM checkpoint.

Use the existing atomic reconciliation implementation. No restored account,
risk budget, retry authorization or order intent leaves this function.
"""

from datetime import timedelta
from .three_engine_replay import (
    ActiveTrading,
    ExitRecovery,
    Snapshot,
    Selection,
    _utc,
    positive,
    resolved,
)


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
        _, trades, seen, _, metadata = checkpoint
        floor = _utc(metadata["clock"])
        if floor >= now:
            return blocked("INVALID_CHECKPOINT_CLOCK")
        batch = {}
        # Reconcile closed roots too. Their execution IDs remain reserved after re-entry.
        owners = {}
        active_contracts = set()
        for key, t in trades.items():
            if (
                key != t.plan.key
                or key not in seen
                or not resolved(t.plan.stock)
                or type(t.closed) is not bool
                or type(t.cancelled) is not bool
                or type(t.fills) is not dict
                or not positive(t.grant, t.plan.size)
                or t.grant > t.plan.size
            ):
                return blocked("INVALID_CHECKPOINT_ROOT")
            for execution, fill in t.fills.items():
                if (
                    type(execution) is not str
                    or not execution.strip()
                    or execution != execution.strip()
                    or type(fill) is not tuple
                    or len(fill) != 3
                    or any(type(x) is not int for x in fill)
                    or not fill[0]
                    or fill[1] <= 0
                    or fill[2] < 0
                    or (fill[0] > 0 and fill[1] > t.plan.limit)
                ):
                    return blocked("INVALID_CHECKPOINT_FILL")
                if owners.setdefault(execution, key) != key:
                    return blocked("SHARED_EXECUTION")
            if (
                sum(max(0, row[0]) for row in t.fills.values()) > t.grant
                or t.owned < 0
                or type(t.covered) is not int
                or t.covered < 0
            ):
                return blocked("INVALID_CHECKPOINT_BALANCE")
            if t.closed:
                if t.owned or t.pending or t.covered or t.exit_phase or t.frozen:
                    return blocked("UNSETTLED_CLOSED_ROOT")
                continue
            if t.plan.stock.key in active_contracts:
                return blocked("MULTIPLE_ACTIVE_ROOTS")
            active_contracts.add(t.plan.stock.key)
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
            for execution in snap.executions:
                if type(execution) is not str or not execution.strip() or execution != execution.strip():
                    return blocked("INVALID_EXECUTION_ID")
                if owners.setdefault(execution, key) != key:
                    return blocked("SHARED_EXECUTION")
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
                    without_stop_or_exit=t.owned - t.covered - working,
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
            shares_without_stop_or_exit=sum(row["without_stop_or_exit"] for row in rows),
            pending_entries=sum(row["pending_entry"] for row in rows),
        )
    except (AttributeError, ValueError, TypeError, KeyError, OverflowError, IndexError):
        return blocked("INVALID_OR_CONFLICTING_RECEIPT")
