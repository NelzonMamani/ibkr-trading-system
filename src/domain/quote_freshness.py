"""Broker quote time admission. Receipt/acquisition clocks are never substitutes."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import copy
from dataclasses import is_dataclass, replace
from datetime import datetime, timezone

from src.config.config_resolver import get_config
from src.domain.market_snapshot import MarketSnapshot

_DATETIME_TYPE = datetime

_TIME_REJECTION_PRIORITY = ('MD_TIMESTAMP_FUTURE', 'MD_STALE', 'MD_TIMESTAMP_UNKNOWN')
TIME_REJECTIONS = frozenset(_TIME_REJECTION_PRIORITY)


def _aware_timestamp(value):
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00')) if isinstance(value, str) else value
    if isinstance(stamp, _DATETIME_TYPE) and stamp.tzinfo is not None and stamp.utcoffset() is not None:
        return stamp
    raise ValueError('expected a timezone-aware timestamp')


def quote_time_rejection(timestamp, source, *, now=None):
    """Return a rejection flag or None for the inclusive [0, maximum age] range."""
    if source != 'LAST_TRADE':
        return 'MD_TIMESTAMP_UNKNOWN'
    try:
        stamp = _aware_timestamp(timestamp)
        age = ((now if now is not None else datetime.now(timezone.utc)) - stamp).total_seconds()
    except (ValueError, TypeError, OverflowError):
        return 'MD_TIMESTAMP_UNKNOWN'
    if age < 0:
        return 'MD_TIMESTAMP_FUTURE'
    if age > int(get_config('IBKR_SNAPSHOT_MAX_AGE_SECONDS')):
        return 'MD_STALE'
    return None


def snapshot_acquisition_rejection(acquired_at, market_timestamp, *, now):
    """Require a snapshot to be acquired between its trade and its use."""
    try:
        acquisition = _aware_timestamp(acquired_at)
        trade = _aware_timestamp(market_timestamp)
        if acquisition > now:
            return 'MD_SNAPSHOT_ASOF_FUTURE'
        if acquisition < trade:
            return 'MD_SNAPSHOT_ASOF_BEFORE_TRADE'
    except (ValueError, TypeError, OverflowError):
        return 'MD_SNAPSHOT_ASOF_UNKNOWN'
    return None


def quote_evidence(timestamp, source, flags=()):
    # Historical rejection stays attached even if a later clock would admit it.
    retained = ['MD_TIMESTAMP_UNKNOWN']
    if _valid_flag_collection(flags):
        retained = sorted(TIME_REJECTIONS.intersection(flags or ()))
    return {
        'timestamp_utc': timestamp.isoformat() if isinstance(timestamp, _DATETIME_TYPE) else timestamp,
        'timestamp_source': source,
        'rejection_flags': retained,
    }


def snapshot_quote_evidence(snapshot):
    evidence = quote_evidence(snapshot.market_timestamp_utc, snapshot.timestamp_source, snapshot.data_quality_flags)
    acquired_at = snapshot.asof_utc
    evidence['snapshot_asof_utc'] = acquired_at.isoformat() if isinstance(acquired_at, _DATETIME_TYPE) else acquired_at
    receipts = {}
    for name in ('request_started_at_utc', 'request_completed_at_utc', 'snapshot_completed_at_utc',
                 'received_at_utc', 'market_data_type_received_at_utc'):
        stamp = getattr(snapshot, name)
        if stamp is not None:
            receipts[name] = stamp.isoformat() if isinstance(stamp, _DATETIME_TYPE) else stamp
    field_receipts = snapshot.field_received_at_utc
    if isinstance(field_receipts, Mapping):
        for name in ('bid', 'ask', 'last'):
            if name in field_receipts:
                receipts[f'field.{name}'] = field_receipts[name]
    elif field_receipts is not None:
        receipts['price_fields'] = None
    if receipts:
        evidence['snapshot_receipts'] = receipts
    return evidence


def confirmed_live_snapshot_feed(snapshot: MarketSnapshot) -> bool:
    """Use the returned feed and reject an explicitly conflicting feed alias."""
    return (
        snapshot.market_data_type_confirmed is True
        and snapshot.returned_market_data_type == 'LIVE'
        and snapshot.market_data_type in ('UNKNOWN', 'LIVE')
    )


def snapshot_completion_consistent(complete, *, snapshot_end, reason, broker_errors) -> bool:
    """Reject explicit contradictions and keep omitted legacy completion metadata."""
    if type(complete) is not bool or type(broker_errors) is not list or broker_errors:
        return False
    if reason == 'NOT_REQUESTED':
        return complete or snapshot_end is None
    if reason == 'snapshot_end':
        return complete and snapshot_end is not None
    return reason == 'required_fields' and not complete and snapshot_end is None


def snapshot_end_precedes_price(
        snapshot_end: datetime | None, market_time: datetime, price_receipts: Iterable[datetime],
) -> bool:
    """Check a supplied snapshot end against its contributing price observations."""
    return snapshot_end is not None and (
        market_time > snapshot_end or any(stamp > snapshot_end for stamp in price_receipts)
    )


def _snapshot_receipt_rejection(receipts, acquired_at, market_time):
    """Validate supplied local receipt clocks against their request interval."""
    invalid = 'MD_SNAPSHOT_RECEIPT_CHRONOLOGY'
    if not isinstance(receipts, Mapping):
        return invalid
    try:
        acquired = _aware_timestamp(acquired_at)
        trade = _aware_timestamp(market_time)
        stamps = {name: _aware_timestamp(stamp) for name, stamp in receipts.items()}
        started = stamps.pop('request_started_at_utc', None)
        completed = stamps.pop('request_completed_at_utc', acquired)
        if not trade <= completed <= acquired or (started is not None and started > completed):
            return invalid
        if any(stamp > completed or (started is not None and stamp < started) for stamp in stamps.values()):
            return invalid
        price_receipts = (stamps[field] for field in ('field.bid', 'field.ask', 'field.last') if field in stamps)
        if snapshot_end_precedes_price(stamps.get('snapshot_completed_at_utc'), trade, price_receipts):
            return invalid
    except (ValueError, TypeError, OverflowError):
        return invalid
    return None


def _valid_flag_collection(flags):
    return flags is None or (
        isinstance(flags, (list, tuple, set, frozenset)) and all(isinstance(flag, str) for flag in flags)
    )


def _retained_time_rejection(flags):
    if not _valid_flag_collection(flags):
        return 'MD_TIMESTAMP_UNKNOWN'
    return next((flag for flag in _TIME_REJECTION_PRIORITY if flag in (flags or ())), None)


def evidence_rejection(evidence, *, now=None):
    if not isinstance(evidence, Mapping):
        return 'MD_TIMESTAMP_UNKNOWN'
    assessed_at = now if now is not None else datetime.now(timezone.utc)
    market_time = evidence.get('timestamp_utc')
    reason = (quote_time_rejection(market_time, evidence.get('timestamp_source'), now=assessed_at)
              or _retained_time_rejection(evidence.get('rejection_flags')))
    if reason is None and 'snapshot_asof_utc' in evidence:
        reason = snapshot_acquisition_rejection(evidence['snapshot_asof_utc'], market_time, now=assessed_at)
    if reason is None and 'snapshot_receipts' in evidence:
        reason = _snapshot_receipt_rejection(evidence['snapshot_receipts'], evidence.get('snapshot_asof_utc'), market_time)
    return reason


def quote_row_contract_ids(row):
    read = row.get if isinstance(row, Mapping) else lambda name: getattr(row, name, None)
    return read('conId'), read('con_id')


def snapshot_quote_security_rejection(row, snapshot: MarketSnapshot | None) -> str | None:
    """Check any supplied contract IDs and the snapshot's stock symbol."""
    camel_id, snake_id = quote_row_contract_ids(row)
    snapshot_id = snapshot.con_id if snapshot is not None else None
    if snapshot is not None and snapshot.symbol != quote_row_symbol(row):
        return 'FOREIGN_QUOTE_SYMBOL'
    if any(type(value) is not int or value <= 0 for value in (camel_id, snake_id, snapshot_id) if value is not None):
        return 'UNVERIFIED_QUOTE_SECURITY'
    if camel_id is not None and snake_id is not None and camel_id != snake_id:
        return 'CONFLICTING_QUOTE_SECURITY'
    row_id = camel_id if camel_id is not None else snake_id
    if row_id is not None and snapshot_id is not None and row_id != snapshot_id:
        return 'FOREIGN_QUOTE_SECURITY'
    return None


def selection_quote_evidence(row, snapshot=None):
    read = row.get if isinstance(row, Mapping) else lambda key, default=None: getattr(row, key, default)
    evidence = read('quote_evidence')
    manual = (str(read('watchlist_source', '')).upper() == 'MANUAL_FOCUS'
              or str(read('promotion_reason', '')).lower() == 'manual_focus')
    if (evidence is None and manual and isinstance(snapshot, MarketSnapshot)
            and quote_row_symbol(row) is not None and snapshot_quote_security_rejection(row, snapshot) is None):
        return snapshot_quote_evidence(snapshot)
    return evidence


def quote_row_symbol(row) -> str | None:
    """Read a usable stock symbol before any quote lookup."""
    symbol = row.get('symbol') if isinstance(row, Mapping) else getattr(row, 'symbol', None)
    return symbol if isinstance(symbol, str) and symbol.strip() else None


def filter_quote_rows(rows, *, stage, rejection_reasons=None, snapshots=None):
    accepted = []
    for row in rows:
        symbol = quote_row_symbol(row)
        if symbol is None:
            print(f'[ROSS][QUOTE][REVALIDATE] stage={stage} reason=INVALID_SYMBOL execution_ineligible=true')
            continue
        evidence = selection_quote_evidence(row, (snapshots or {}).get(symbol))
        reason = evidence_rejection(evidence)
        stored_evidence = (row.get('quote_evidence') if isinstance(row, Mapping)
                           else getattr(row, 'quote_evidence', None))
        if reason is None and stored_evidence is None:
            try:
                if isinstance(row, Mapping):
                    row = {**row, 'quote_evidence': evidence}
                elif is_dataclass(row):
                    row = replace(row, quote_evidence=evidence)
                else:
                    row = copy(row)
                    row.quote_evidence = evidence
            except (AttributeError, TypeError, ValueError):
                reason = 'INVALID_QUOTE_ROW'
        if reason is None:
            accepted.append(row)
        else:
            symbol = symbol.upper()
            print(f'[ROSS][QUOTE][REVALIDATE] stage={stage} symbol={symbol} reason={reason} execution_ineligible=true')
            if rejection_reasons is not None:
                rejection_reasons[symbol] = reason
    return accepted


def ross_intent_quote_rejection(intent, mode):
    """Temporal backstop for active Ross intents, including validation aliases."""
    if str(getattr(mode, 'value', mode)).upper() not in {'READ_ONLY', 'PAPER', 'LIVE'}:
        return None
    if str(getattr(intent, 'strategy_name', '')).lower() not in {'rossmomentumstrategyv1', 'ross_momentum', 'rossmomentumstrategy'}:
        return None
    retained = _retained_time_rejection(getattr(intent, 'data_quality_flags', None))
    if retained:
        return retained
    evidence = getattr(intent, 'quote_evidence', None)
    if not isinstance(evidence, Mapping):
        return 'MD_TIMESTAMP_UNKNOWN'
    reason = evidence_rejection(evidence.get('selection'))
    if reason is None and evidence.get('snapshot') is not None:
        snapshot = evidence['snapshot']
        assessed = datetime.now(timezone.utc)
        reason = evidence_rejection(snapshot, now=assessed)
        if reason is None:
            receipts = snapshot.get('snapshot_receipts', {})
            if 'field.bid' in receipts or 'field.ask' in receipts:
                from src.market_data.ross_book_clock import book_rejection
                reason = book_rejection(receipts.get('field.bid'), receipts.get('field.ask'), assessed)
    return reason


def filter_ross_quote_intents(intents, mode, *, stage, rejection_reasons=None):
    accepted = []
    for intent in intents:
        reason = ross_intent_quote_rejection(intent, mode)
        if reason:
            print(f'[ROSS][QUOTE][INTENT_REJECT] stage={stage} symbol={intent.symbol} reason={reason}')
            if rejection_reasons is not None:
                rejection_reasons[str(intent.symbol).upper()] = reason
        else:
            accepted.append(intent)
    return accepted
