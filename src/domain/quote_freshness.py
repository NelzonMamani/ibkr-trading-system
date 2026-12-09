"""Broker quote time admission. Receipt/acquisition clocks are never substitutes."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone

from src.config.config_resolver import get_config

_DATETIME_TYPE = datetime

TIME_REJECTIONS = frozenset({'MD_TIMESTAMP_FUTURE', 'MD_STALE', 'MD_TIMESTAMP_UNKNOWN'})


def _aware_timestamp(value):
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00')) if isinstance(value, str) else value
    if isinstance(stamp, _DATETIME_TYPE) and stamp.tzinfo is not None and stamp.utcoffset() is not None:
        return stamp
    raise ValueError('expected a timezone-aware timestamp')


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


def quote_time_rejection(timestamp, source, *, now=None):
    """Return a rejection flag or None for the inclusive [0, maximum age] range."""
    if source != 'LAST_TRADE':
        return 'MD_TIMESTAMP_UNKNOWN'
    try:
        stamp = (datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
                 if isinstance(timestamp, str) else timestamp)
        if not isinstance(stamp, _DATETIME_TYPE) or stamp.tzinfo is None or stamp.utcoffset() is None:
            return 'MD_TIMESTAMP_UNKNOWN'
        age = ((now if now is not None else datetime.now(timezone.utc)) - stamp).total_seconds()
    except (ValueError, TypeError, OverflowError):
        return 'MD_TIMESTAMP_UNKNOWN'
    if age < 0:
        return 'MD_TIMESTAMP_FUTURE'
    if age > int(get_config('IBKR_SNAPSHOT_MAX_AGE_SECONDS')):
        return 'MD_STALE'
    return None


def quote_evidence(timestamp, source, flags=()):
    # Historical rejection stays attached even if a later clock would admit it.
    return {'timestamp_utc': timestamp.isoformat() if isinstance(timestamp, _DATETIME_TYPE) else timestamp, 'timestamp_source': source,
            'rejection_flags': sorted(TIME_REJECTIONS.intersection(flags or ()))}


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
        snapshot_end = stamps.get('snapshot_completed_at_utc')
        if snapshot_end is not None and (
            trade > snapshot_end
            or any(stamps.get(field, snapshot_end) > snapshot_end for field in ('field.bid', 'field.ask', 'field.last'))
        ):
            return invalid
    except (ValueError, TypeError, OverflowError):
        return invalid
    return None


def evidence_rejection(evidence, *, now=None):
    if not isinstance(evidence, Mapping):
        return 'MD_TIMESTAMP_UNKNOWN'
    assessed_at = now if now is not None else datetime.now(timezone.utc)
    market_time = evidence.get('timestamp_utc')
    reason = quote_time_rejection(market_time, evidence.get('timestamp_source'), now=assessed_at)
    if reason is None:
        reason = next((flag for flag in ('MD_TIMESTAMP_FUTURE', 'MD_STALE', 'MD_TIMESTAMP_UNKNOWN')
                       if flag in (evidence.get('rejection_flags') or ())), None)
    if reason is None and 'snapshot_asof_utc' in evidence:
        reason = snapshot_acquisition_rejection(evidence['snapshot_asof_utc'], market_time, now=assessed_at)
    if reason is None and 'snapshot_receipts' in evidence:
        reason = _snapshot_receipt_rejection(evidence['snapshot_receipts'], evidence.get('snapshot_asof_utc'), market_time)
    return reason


def selection_quote_evidence(row, snapshot=None):
    read = row.get if isinstance(row, Mapping) else lambda key, default=None: getattr(row, key, default)
    evidence = read('quote_evidence')
    manual = (str(read('watchlist_source', '')).upper() == 'MANUAL_FOCUS'
              or str(read('promotion_reason', '')).lower() == 'manual_focus')
    if evidence is None and manual and snapshot is not None:
        # User selection owns the stock choice, not market-time authority. Only
        # an actual broker snapshot can supply missing manual-row quote facts.
        return quote_evidence(getattr(snapshot, 'market_timestamp_utc', None),
                              getattr(snapshot, 'timestamp_source', 'UNKNOWN'),
                              getattr(snapshot, 'data_quality_flags', ()))
    return evidence


def filter_quote_rows(rows, *, stage, rejection_reasons=None, snapshots=None):
    accepted = []
    for row in rows:
        read = row.get if isinstance(row, Mapping) else lambda key, default=None: getattr(row, key, default)
        evidence = selection_quote_evidence(row, (snapshots or {}).get(read('symbol')))
        reason = evidence_rejection(evidence)
        if reason is None:
            if read('quote_evidence') is None:
                from copy import copy
                from dataclasses import is_dataclass, replace
                if isinstance(row, Mapping):
                    row = {**row, 'quote_evidence': evidence}
                elif is_dataclass(row):
                    row = replace(row, quote_evidence=evidence)
                else:
                    row = copy(row)
                    row.quote_evidence = evidence
            accepted.append(row)
        else:
            symbol = str(read('symbol') or '').upper()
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
    flags = getattr(intent, 'data_quality_flags', ()) or ()
    retained = next((flag for flag in ('MD_TIMESTAMP_FUTURE', 'MD_STALE', 'MD_TIMESTAMP_UNKNOWN') if flag in flags), None)
    if retained:
        return retained
    evidence = getattr(intent, 'quote_evidence', None)
    if not isinstance(evidence, Mapping):
        return 'MD_TIMESTAMP_UNKNOWN'
    reason = evidence_rejection(evidence.get('selection'))
    if reason is None and evidence.get('snapshot') is not None:
        reason = evidence_rejection(evidence['snapshot'])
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
