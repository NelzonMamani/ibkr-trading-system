"""Bounded READ_ONLY watch history and optional same-cycle ten-second refinement."""
from dataclasses import dataclass
from decimal import Decimal
from datetime import datetime, timedelta, timezone
from math import isfinite
from threading import Lock
from time import monotonic
from weakref import WeakKeyDictionary

from src.config.runtime_config import RunMode
from src.core.acquisition import (
    AcquisitionDeadlineExceeded, acquisition_deadline, bounded_timeout, checkpoint,
    contract_key, cycle_cache,
)
from src.market_data.candidate_identity import CandidateIdentity

from src.market_data.session_pct_change import resolve_market_session_context, _session_elapsed_and_full_seconds
from src.strategies.common.candles.candle_types import Candle


@dataclass(frozen=True)
class WatchMinute(Candle):
    symbol: str = ""
    con_id: int = 0
    wap: float | None = None


@dataclass(frozen=True)
class WatchTenSeconds(Candle):
    symbol: str = ""
    con_id: int = 0


def session_window(end):
    if not isinstance(end, datetime) or end.utcoffset() is None:
        return None, 0
    session = resolve_market_session_context(end).coarse
    if session not in ("PRE", "RTH", "AH"):
        return None, 0
    elapsed, _ = _session_elapsed_and_full_seconds(session, end)
    return session, elapsed // 60


def _with_waps(history, normalized, identity):
    """Use only the detached native receipt. Absent WAP leaves the chart usable."""
    waps = history.raw_source_waps
    if not isinstance(waps, tuple) or len(waps) != len(normalized):
        waps = (None,) * len(normalized)
    result = []
    for value, raw, bar in zip(waps, history, normalized):
        current = getattr(raw, "wap", None)
        if (type(value) not in (int, float, Decimal) or type(current) is not type(value)
                or (type(value) is Decimal and not value.is_finite())
                or (type(current) is Decimal and not current.is_finite())
                or value != current or not 0 < value < 2**63 or not bar.low <= float(value) <= bar.high):
            result.append(WatchMinute(**vars(bar), symbol=identity.symbol, con_id=identity.con_id))
            continue
        result.append(WatchMinute(**vars(bar), symbol=identity.symbol, con_id=identity.con_id, wap=float(value)))
    return tuple(result)


# Keep optional work subordinate to the scanner. The native history owner also
# enforces durable broker pacing across all consumers and cancels on timeout.
_lock = Lock()
_next_attempt = WeakKeyDictionary()


def _qualified(row, client, native, epoch, client_id):
    """Reuse only an unambiguous contract from this scan, never requalify."""
    from ibapi.contract import Contract

    symbol, con_id = row.get("symbol"), row.get("con_id")
    if (type(symbol) is not str or not symbol or symbol != symbol.upper().strip()
            or type(con_id) is not int or con_id <= 0 or row.get("con_id_is_synthetic")
            or row.get("instrument_type") != "STK" or row.get("currency") != "USD"
            or not row.get("primary_exchange") or row.get("halted") or row.get("ssr")):
        return None
    for key, values in (cycle_cache() or {}).items():
        if (not isinstance(key, tuple) or len(key) != 6 or key[:2] != ("qualified", id(client))
                or key[3:] != (id(native), epoch, client_id) or len(values) != 1):
            continue
        contract = values[0]
        if (key[2] == contract_key(contract)
                and type(contract.conId) is int and contract.conId == con_id
                and contract.symbol == symbol and contract.secType == "STK" and contract.currency == "USD"
                and contract.primaryExchange == row["primary_exchange"]
                and contract.exchange == row.get("exchange") and contract.exchange
                and (not row.get("trading_class") or contract.tradingClass == row["trading_class"])
                and (not row.get("local_symbol") or contract.localSymbol == row["local_symbol"])):
            # Provider qualification can retain an ib_insync.Stock even on
            # the native transport. Copy only the exact qualified identity to
            # an SDK Contract, without calling a resolver or mutating cache.
            descriptor = Contract()
            for field in ("conId", "symbol", "secType", "exchange", "primaryExchange",
                          "currency", "localSymbol", "tradingClass"):
                setattr(descriptor, field, getattr(contract, field))
            if contract_key(descriptor) == key[2]:
                return descriptor
    return None


def acquire_watch_history(watch, focus, *, market_data_client, provider, run_mode, deadline_s, as_of):
    """Return ({symbol: UTC minute candles}, status). No connect, retry or fallback."""
    if (run_mode is not RunMode.READ_ONLY or not watch or market_data_client is None
            or getattr(provider, "source_name", None) != "IBKR"
            or getattr(provider, "market_data_client", None) is not market_data_client):
        return {}, "NOT_APPLICABLE"
    try:
        if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
            return {}, "INVALID_CLOCK"
        deadline = monotonic() + 2.0
        if deadline_s is not None:
            if type(deadline_s) not in (int, float) or not isfinite(deadline_s):
                return {}, "INVALID_DEADLINE"
            deadline = min(deadline, deadline_s - 1.0)
        with acquisition_deadline(deadline):
            if bounded_timeout(2.0) < .5:
                return {}, "INSUFFICIENT_BUDGET"
            remaining = monotonic() + bounded_timeout(2.0)
            return _acquire(watch, focus, market_data_client, as_of, min(deadline, remaining))
    except AcquisitionDeadlineExceeded:
        return {}, "TIMEOUT"
    except Exception as exc:
        # AcquisitionCancelled inherits BaseException and must propagate.
        return {}, "HISTORY_ERROR_" + type(exc).__name__


def acquire_watch_ten_seconds(row, *, focus, market_data_client, provider, run_mode, deadline_s, as_of):
    """Consume one successful minute capture's remaining budget, never renew it."""
    client = market_data_client
    if (run_mode is not RunMode.READ_ONLY or focus or client is None
            or getattr(provider, "source_name", None) != "IBKR"
            or getattr(provider, "market_data_client", None) is not client):
        return (), "NOT_APPLICABLE"
    try:
        cache = cycle_cache()
        with _lock:
            ticket = cache.pop(("watch_refinement", id(client)), None) if cache else None
        if not ticket or ticket[0] != as_of:
            return (), "NO_MINUTE_CAPTURE"
        deadline = ticket[1]
        if deadline_s is not None:
            if type(deadline_s) not in (int, float) or not isfinite(deadline_s):
                return (), "INVALID_DEADLINE"
            deadline = min(deadline, deadline_s - 1.0)
        with acquisition_deadline(deadline):
            if bounded_timeout(2.0) < .5:
                return (), "INSUFFICIENT_BUDGET"
            captured, status = _acquire([row], [], client, as_of, deadline, ticket=ticket)
            return captured.get(row["symbol"], ()), status
    except AcquisitionDeadlineExceeded:
        return (), "TIMEOUT"
    except Exception as exc:
        return (), "HISTORY_ERROR_" + type(exc).__name__


def _acquire(watch, focus, client, as_of, deadline, *, ticket=None):
    from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
    from src.adapters.data.historical_data_provider import _normalize_intraday_history
    from src.ibkr.market_data_client import MarketDataClient, historical_binding_result, historical_request_spec

    native = getattr(client, "ib", None)
    if type(client) is not MarketDataClient or type(native) is not IbkrClient:
        return {}, "UNSUPPORTED_CLIENT"
    epoch, client_id = native._position_connection_epoch, native.client_id

    def valid():
        return (client.ib is native and native.readonly_enabled is True and native.isConnected()
                and type(epoch) is int and epoch >= 0 and native._position_connection_epoch == epoch
                and type(client_id) is int and native.client_id == native.clientId == client_id
                and not native._stop_event.is_set())

    if not valid():
        return {}, "SOURCE_UNAVAILABLE"
    focused = {row["symbol"] for row in focus}
    symbols = [row.get("symbol") for row in watch]
    # Rotate through a persistent watchlist instead of repeatedly sampling
    # only the first rejected stock. Never advance on an ineligible scan.
    with _lock:
        _, previous = _next_attempt.get(native, (0, None))
    start = symbols.index(previous) + 1 if previous in symbols else 0
    for row in list(watch[start:]) + list(watch[:start]):
        if row.get("symbol") not in focused and symbols.count(row.get("symbol")) == 1:
            contract = _qualified(row, client, native, epoch, client_id)
            if contract is not None:
                break
    else:
        return {}, "NO_QUALIFIED_WATCH"
    identity = CandidateIdentity.from_contract(contract)
    binding = (id(native), epoch, client_id, identity)
    if ticket and (ticket[2] != binding or native._request_id_conflicted(ticket[3])):
        return {}, "SOURCE_CHANGED"
    step = 10 if ticket else 60
    end = as_of.astimezone(timezone.utc).replace(second=as_of.second // step * step, microsecond=0)
    session, elapsed = session_window(end)
    if not session:
        return {}, "SESSION_CLOSED"
    # Cover all elapsed session minutes without changing dispatch count or timeout.
    count = 30 if ticket else max(60, elapsed)
    duration = f"{count * step} S"
    size = "10 secs" if ticket else "1 min"
    wire_end = end.strftime("%Y%m%d-%H:%M:%S")
    spec = historical_request_spec(end_date_time=wire_end, duration_str=duration,
        bar_size_setting=size, what_to_show="TRADES", use_rth=0, format_date=2,
        keep_up_to_date=False, chart_options=[])
    if not ticket:
        checkpoint()
        with _lock:
            now = monotonic()
            if now < _next_attempt.get(native, (0, None))[0]:
                return {}, "COOLDOWN"
            _next_attempt[native] = (now + 60, identity.symbol)
    checkpoint()
    history = client._history_request(contract, expected_client=native, expected_connection_epoch=epoch,
        endDateTime=wire_end, durationStr=duration, barSizeSetting=size, whatToShow="TRADES",
        useRTH=False, formatDate=2)
    checkpoint()
    if not valid() or CandidateIdentity.from_contract(contract) != identity:
        return {}, "SOURCE_CHANGED"
    history = historical_binding_result(history, contract, spec)
    if history.status != "COMPLETE_BARS":
        return {}, history.status
    if (history.end_received is not True or history.contract_identity != identity
            or history.dispatched_contract_identity != identity or history.request_spec != spec
            or type(history.request_id) is not int or history.request_id <= 0
            or native._request_id_conflicted(history.request_id)
            or not 0 < len(history) <= count or history.source_bar_count != len(history)
            or history.raw_source_bars is None or history.partial_count or history.error_code is not None):
        return {}, "INVALID_HISTORY"
    # formatDate=2 intraday callbacks are epoch seconds. Never permit a
    # float rounded onto a minute or a timezone-ambiguous text fallback.
    for raw in history:
        stamp = getattr(raw, "date", None)
        if type(stamp) is str and stamp.isascii() and stamp.isdigit() and len(stamp) <= 11:
            stamp = int(stamp)
        if (type(stamp) is not int or stamp % step
                or not end.timestamp() - count * step <= stamp < end.timestamp()):
            return {}, "INVALID_BARS"
    normalized = _normalize_intraday_history(history, contract=contract, requested_bars=count, retain_all=True)
    if normalized.normalization_rejected_count or any(
            not end - timedelta(seconds=count * step) <= bar.timestamp < end for bar in normalized.bars):
        return {}, "INVALID_BARS"
    if ticket:
        if history.request_id == ticket[3] or native._request_id_conflicted(ticket[3]):
            return {}, "REQUEST_CONFLICT"
        if len(normalized) != count or any(
                bar.timestamp != end - timedelta(seconds=step * (count - index))
                or not all(isfinite(x) and 0 < x < 2**63 for x in
                           (bar.open, bar.high, bar.low, bar.close, bar.volume))
                or not bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high
                for index, bar in enumerate(normalized)):
            return {}, "INVALID_TEN_SECOND_BARS"
        candles = tuple(WatchTenSeconds(**vars(bar), symbol=identity.symbol, con_id=identity.con_id)
                        for bar in normalized.bars)
        return {identity.symbol: candles}, "COMPLETE_BARS"
    result = _with_waps(history, normalized, identity)
    cache = cycle_cache()
    if cache is not None and not focus:
        cache[("watch_refinement", id(client))] = (as_of, deadline, binding, history.request_id)
    return {identity.symbol: result}, "COMPLETE_BARS"
