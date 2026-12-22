from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
import json
import os
import tempfile
import threading

from pathlib import Path
from typing import Any, Optional

from src.runtime.async_runtime_bootstrap import safe_import_ib_insync
from src.ibkr.market_data_client import (
    HistoricalDataResult,
    HistoricalVolumeResult,
    average_daily_bar_volume,
    historical_result,
)
from src.core.acquisition import history_enrichment, history_attempt_cache

from src.market_data.candidate_identity import CandidateIdentity, bridge_identity_keys
from src.market_data.session_pct_change import (
    compute_phase_aware_rvol,
    compute_scanner_rvol,
    compute_session_aligned_pct_change,
    normalize_session_label,
    previous_valid_trading_day,
)


_REFERENCE_IO_LOCK = threading.RLock()


@dataclass(frozen=True)
class ResolvedReferenceBundle:
    reference_price: Optional[float]
    reference_label: str
    pct_change_resolved: Optional[float]
    gap_pct_resolved: Optional[float]
    pct_source: str
    gap_source: str
    context_status: str
    execution_ready: bool
    prep_only: bool


@dataclass(frozen=True)
class HistoricalDailyBar:
    trading_date: str
    close: Optional[float]
    volume: Optional[int]


@dataclass(frozen=True)
class CanonicalReferenceResult:
    identity_key: str
    symbol: str
    qualified_identity: CandidateIdentity
    reference_price: Optional[float]
    reference_label: str
    reference_source: str
    reference_quality_tier: str
    reference_resolved: bool
    continuity_usable_reference: bool
    qualification_usable_reference: bool
    execution_usable_reference: bool
    reference_asof_trading_date: Optional[str]
    reference_semantics: str
    reference_trading_date: Optional[str]
    reference_is_previous_completed_session: bool
    avg_volume_20d: Optional[int]
    average_daily_volume_window_days: Optional[int]
    adv20_source: str
    adv20_resolved: bool
    expected_phase_volume: Optional[float]
    rvol_discovery: Optional[float]
    rvol_phase: Optional[float]
    history_lookup_key_used: Optional[str]
    reference_failure_reason: Optional[str]
    rvol_failure_reason: Optional[str]
    reference_degraded: bool
    reference_synthetic: bool
    historical_outcome: Optional[str] = None
    historical_end_received: Optional[bool] = None
    adv20_outcome: Optional[str] = None
    completed_pct: Optional[float] = None
    completed_rvol: Optional[float] = None
    completed_date: Optional[str] = None


def _completed_display(bars, now):
    """Same-series, completed RTH comparisons for closed-market preparation only."""
    from datetime import timedelta
    from math import isfinite
    from src.config.config_resolver import get_config
    from src.market_data.session_pct_change import _pct_change

    if isinstance(bars, HistoricalDataResult):
        if not bars.completed or bars.fallback_attempted:
            return {}
        if bars.request_spec is not None and bars.request_spec.use_rth != 1:
            return {}
    local = now.astimezone(ZoneInfo("America/New_York"))
    excluded = {str(d) for d in (get_config("MARKET_HOLIDAYS") or ())}
    day = local.date()
    early = get_config("MARKET_EARLY_CLOSE_TIME")
    half_days = get_config("MARKET_HALF_DAYS") or ()
    from datetime import time as clock_time
    close_time = early if day in half_days and isinstance(early, clock_time) else clock_time(16)
    if local.time() < close_time:
        day -= timedelta(days=1)
    dates = []
    while len(dates) < 21:
        if day.weekday() < 5 and day.isoformat() not in excluded:
            dates.append(day)
        day -= timedelta(days=1)
    series = {}
    for bar in bars:
        d = _parse_trading_date(bar.trading_date)
        if d is None or d in series or d > local.date():
            return {}
        series[d] = bar
    if not all(d in series for d in dates[:2]):
        return {}
    close, previous = (series[d].close for d in dates[:2])
    if not all(type(v) in (float, int) and 0 < v < 1e15 for v in (close, previous)):
        return {}
    pct = _pct_change(close, previous)
    if not isfinite(pct):
        return {}
    result = dict(completed_date=dates[0].isoformat(), completed_pct=pct)
    if all(d in series for d in dates):
        # Both sides use exactly the same RTH daily bar units. Never mix a
        # cumulative tick with historical counts or include the numerator day.
        daily = [series[d] for d in dates]
        cutoff = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        if average_daily_bar_volume(daily, 21, now=cutoff)[1] == 21:
            total = sum(int(bar.volume) for bar in daily[1:])
            if total > 0:
                result["completed_rvol"] = round(int(daily[0].volume) * 20 / total, 2)
    return result


class ReferenceCacheSizeLimitError(ValueError):
    """Optional owner's prospective exact serialized cache exceeds its budget."""


class PersistentReferenceCache:
    def __init__(self, path: Path | str = Path("data/reference/reference_cache.json"), *, max_bytes: int | None = None) -> None:
        if max_bytes is not None and (type(max_bytes) is not int or max_bytes <= 0):
            raise ValueError("max_bytes must be a positive integer or None")
        self.max_bytes = max_bytes
        self.path = Path(path)
        self._loaded = False
        self._store: dict[str, dict[str, Any]] = {}

    def _load(self) -> None:
        with _REFERENCE_IO_LOCK:
            if self._loaded:
                return
            self._loaded = True
            try:
                payload = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                payload = {}
            self._store = payload if isinstance(payload, dict) else {}

    def get(self, key: str, *, trading_date: str | None) -> Optional[dict[str, Any]]:
        self._load()
        payload = self._store.get(key)
        if not isinstance(payload, dict):
            return None
        if trading_date and payload.get("cache_trading_date") not in {None, trading_date}:
            return None
        return payload

    def discard(self, keys: tuple[str, ...]) -> None:
        self._publish(keys, None)

    def put(self, keys: tuple[str, ...], record: dict[str, Any]) -> None:
        self._publish(keys, record)

    def _publish(self, keys, record):
        # Multiple existing resolver instances share this file in one runtime.
        # Merge current disk contents; never erase another reference namespace.
        from copy import deepcopy
        with _REFERENCE_IO_LOCK:
            self._loaded = False
            self._load()
            if record is None and not self.path.exists():
                return # Preserve legacy discard-without-file: no publication or new I/O permission.
            prospective = self._store if self.max_bytes is None else deepcopy(self._store)
            for key in keys:
                if record is None:
                    prospective.pop(key, None)
                else:
                    prospective[key] = deepcopy(record)
            encoded = None
            if self.max_bytes is not None:
                encoded = json.dumps(prospective, indent=2, sort_keys=True).encode("utf-8")
                if len(encoded) > self.max_bytes:
                    raise ReferenceCacheSizeLimitError(
                        f"Reference cache bytes {len(encoded)} exceed maximum {self.max_bytes}")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                mode = {"mode":"w", "encoding":"utf-8"} if encoded is None else {"mode":"wb"}
                with tempfile.NamedTemporaryFile(**mode, dir=self.path.parent,
                        prefix=self.path.name+".", suffix=".tmp", delete=False) as handle:
                    temporary = Path(handle.name)
                    if encoded is None:
                        json.dump(prospective, handle, indent=2, sort_keys=True)
                    else:
                        handle.write(encoded)
                os.replace(temporary, self.path)
                if self.max_bytes is not None:
                    self._store = prospective
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)

    @staticmethod
    def _pre_contract_conflicts(identity, source):
        # Sparse scanner details are common. Never override an explicit mismatch.
        if not isinstance(source, dict):
            return True
        return any(getattr(identity, field) and source.get(field)
                   and getattr(identity, field) != source[field]
                   for field in ("symbol", "con_id", "sec_type", "currency",
                                 "primary_exchange", "local_symbol", "trading_class"))

    def premarket_record(self, identity: CandidateIdentity, *, observed_at: datetime) -> dict[str, Any] | None:
        """Read detached, same-security/day PRE acquisition state, never a quote."""
        from copy import deepcopy
        if type(identity.con_id) is not int or identity.con_id <= 0 or observed_at.tzinfo is None:
            return None
        record = self.get("premarket:" + identity.key,
            trading_date=observed_at.astimezone(NY_TZ).date().isoformat())
        if (not record or record.get("cache_trading_date") != observed_at.astimezone(NY_TZ).date().isoformat()
                or record.get("source") != "IBKR_TRADES_1M_END_CONFIRMED"):
            return None
        source = record.get("source_identity")
        has_measurement = record.get("bars") or record.get("status") in {
            "COMPLETE_PRE", "COMPLETE_TO_OBSERVATION"}
        if (record.get("identity") != {"symbol": identity.symbol, "con_id": identity.con_id}
                or (source is not None and self._pre_contract_conflicts(identity, source))
                or (has_measurement and (not isinstance(source, dict)
                    or source.get("symbol") != identity.symbol or source.get("sec_type") != "STK"
                    or type(source.get("con_id")) is not int or source["con_id"] != identity.con_id))):
            # Do not let a conflicting reader overwrite the original security.
            return {"status": "CONFLICTED", "reason": "PRE_REFERENCE_READER_CONTRACT_CONFLICT"}
        return deepcopy(record)

    def retain_premarket(self, identity: CandidateIdentity, history: HistoricalDataResult, *, observed_at: datetime) -> dict[str, Any]:
        """Increment completed 1m PRE coverage in the existing reference store.

        Native end completion is necessary but not full-session coverage. Only
        contiguous original-clock bars from NY04:00 establish this measurement.
        Store at most330 bars, retaining completion through RTH without price
        freshness substitution. Conflicting revisions fail closed for this day.
        """
        from copy import deepcopy
        from datetime import timedelta
        from dataclasses import asdict
        from math import isfinite
        from src.strategies.common.candles.candle_types import Candle
        from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection
        missing = {"status": "MISSING", "reason": "PRE_REFERENCE_IDENTITY_OR_CLOCK_MISSING"}
        if (type(identity.con_id) is not int or identity.con_id <= 0 or not identity.symbol
                or observed_at.tzinfo is None):
            return missing
        local = observed_at.astimezone(NY_TZ)
        start = local.replace(hour=4, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        session_end = local.replace(hour=9, minute=30, second=0, microsecond=0).astimezone(timezone.utc)
        end = min(observed_at.replace(second=0, microsecond=0), session_end)
        if local.weekday() >= 5 or end <= start:
            return {"status": "MISSING", "reason": "PRE_REFERENCE_OUTSIDE_TRADING_DATE"}
        old = self.premarket_record(identity, observed_at=observed_at) or {}
        if old.get("status") == "CONFLICTED":
            return deepcopy(old)
        record = {"identity": {"symbol": identity.symbol, "con_id": identity.con_id},
            "cache_trading_date": local.date().isoformat(), "timezone": "America/New_York",
            "session_start": start.isoformat(), "session_end": session_end.isoformat(),
            "source": "IBKR_TRADES_1M_END_CONFIRMED", "bootstrap_attempted": True,
            "observed_at": observed_at.isoformat(), "status": "MISSING", "bars": []}
        record["acquisition_status"] = history.status if isinstance(history,HistoricalDataResult) else "UNVERIFIED"
        record["acquisition_end_received"] = history.end_received if isinstance(history,HistoricalDataResult) else False
        source_identity = history.contract_identity if isinstance(history, HistoricalDataResult) else None
        matching_identity = bool(isinstance(source_identity, CandidateIdentity) and source_identity.symbol == identity.symbol
            and type(source_identity.con_id) is int and source_identity.con_id == identity.con_id and source_identity.sec_type == "STK")
        usable = bool(isinstance(history, HistoricalDataResult) and history.completed and matching_identity)
        # An explicit changed identity invalidates the observation; an absent or
        # incomplete new acquisition cannot erase an already completed reference.
        if source_identity is not None and not matching_identity:
            record["reason"] = "PRE_REFERENCE_SOURCE_IDENTITY_CONFLICT"
            if not old:
                self.put(("premarket:"+identity.key,), deepcopy(record))
            return deepcopy(record)
        contract_fields = ("symbol", "con_id", "sec_type", "currency", "primary_exchange", "local_symbol", "trading_class")
        retained_source = old.get("source_identity") or {}
        if matching_identity:
            source = asdict(source_identity)
            if any(retained_source.get(k) and source.get(k)
                    and retained_source[k] != source[k]
                    for k in contract_fields):
                record.update(status="CONFLICTED", reason="PRE_REFERENCE_RETAINED_CONTRACT_CONFLICT")
                self.put(("premarket:"+identity.key,),deepcopy(record))
                return deepcopy(record)
            if self._pre_contract_conflicts(identity, source):
                record["reason"] = "PRE_REFERENCE_SOURCE_IDENTITY_CONFLICT"
                return record
        try:
            prior_at = datetime.fromisoformat(old["observed_at"]) if old else None
            if prior_at and (prior_at.tzinfo is None or prior_at > observed_at):
                return {**record, "reason": "PRE_REFERENCE_FUTURE_RETAINED_FACTS"}
            merged = {}
            if old.get("bars") and (old.get("source_identity", {}).get("con_id") != identity.con_id
                    or old.get("source_identity", {}).get("symbol") != identity.symbol
                    or old.get("session_start") != start.isoformat() or old.get("session_end") != session_end.isoformat()
                    or old.get("end_received") is not True):
                raise ValueError("invalid retained authority")
            for row in old.get("bars", []):
                stamp = datetime.fromisoformat(row[0])
                if stamp.tzinfo is None or not start <= stamp < end:
                    raise ValueError("invalid retained clock")
                if stamp in merged:
                    raise ValueError("duplicate retained clock")
                merged[stamp] = tuple(row[1:])
            incoming_stamps = set()
            new_coverage = False
            if usable:
                for field in contract_fields:
                    if retained_source.get(field):
                        source[field] = retained_source[field]
                record["source_identity"] = source
                record["request_id"] = history.request_id
                for bar in history:
                    raw = getattr(bar, "timestamp", None) or getattr(bar, "date", None)
                    stamp = datetime.fromisoformat(raw) if isinstance(raw, str) else raw
                    if not isinstance(stamp, datetime) or stamp.tzinfo is None:
                        raise ValueError("missing source clock")
                    # Do not import RTH/previous-day/forming data into PRE.
                    if not start <= stamp < end or stamp+timedelta(minutes=1) > end:
                        continue
                    if stamp in incoming_stamps:
                        raise ValueError("duplicate source clock")
                    incoming_stamps.add(stamp)
                    values = tuple(getattr(bar, k) for k in ("open", "high", "low", "close", "volume"))
                    if any(isinstance(v, bool) or not isfinite(float(v)) for v in values):
                        raise ValueError("invalid source values")
                    values = tuple(float(v) for v in values)
                    if stamp in merged and merged[stamp] != values:
                        record.update(status="CONFLICTED", reason="PRE_REFERENCE_REVISION_CONFLICT")
                        self.put(("premarket:"+identity.key,), deepcopy(record))
                        return deepcopy(record)
                    new_coverage = new_coverage or stamp not in merged
                    merged[stamp] = values
            ordered = sorted(merged.items())
            expected = int((end-start).total_seconds()//60)
            candles = [Candle(*values, timestamp=stamp) for stamp, values in ordered]
            if (len(ordered)>330 or any(not start<=stamp<end for stamp,_ in ordered)
                    or abcd_candle_rejection(candles, observed_at_utc=observed_at, require_clock=True)):
                raise ValueError("invalid PRE geometry")
            record["bars"] = [[stamp.isoformat(), *values] for stamp, values in ordered]
            record["source_identity"] = record.get("source_identity", old.get("source_identity"))
            record["source_observed_at"] = observed_at.isoformat() if new_coverage else old.get("source_observed_at", observed_at.isoformat())
            record["end_received"] = bool(usable or old.get("end_received"))
            complete = bool(record["end_received"] and len(ordered)==expected
                and all(stamp == start+timedelta(minutes=i) for i,(stamp,_) in enumerate(ordered)))
            record.update(coverage_start=start.isoformat(), coverage_end=end.isoformat(),
                completed_count=len(ordered), expected_count=expected,
                status=("COMPLETE_PRE" if end==session_end else "COMPLETE_TO_OBSERVATION") if complete else "PARTIAL",
                reason=None if complete else "PRE_REFERENCE_COVERAGE_INCOMPLETE")
            if complete:
                record.update(high=max(c.high for c in candles), low=min(c.low for c in candles))
            if old.get("status")=="COMPLETE_PRE" and record.get("bars")==old.get("bars"):
                if any(old.get(k)!=record.get(k) for k in ("high","low","completed_count","expected_count","coverage_start","coverage_end")):
                    record.update(status="CONFLICTED", reason="PRE_REFERENCE_RETAINED_MEASUREMENT_CONFLICT")
                    self.put(("premarket:"+identity.key,),deepcopy(record))
                    return deepcopy(record)
                if usable and any(source.get(k) and not retained_source.get(k) for k in contract_fields):
                    old = {**old, "source_identity": source}
                    self.put(("premarket:"+identity.key,), deepcopy(old))
                return deepcopy(old)
            self.put(("premarket:"+identity.key,), deepcopy(record))
            return deepcopy(record)
        except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
            record.update(status="MISSING", reason="PRE_REFERENCE_INVALID_SOURCE_OR_RETAINED_FACTS", bars=[])
            if not old:
                self.put(("premarket:"+identity.key,), deepcopy(record))
            return deepcopy(record)


NY_TZ = ZoneInfo("America/New_York")


class CanonicalReferenceResolver:
    REFERENCE_QUALITY_BY_SOURCE = {
        "IBKR_PREV_CLOSE": "PRIMARY",
        "HISTORICAL_LAST_RTH_CLOSE": "PRIMARY",
        "PERSISTENT_CACHE_PREV_CLOSE": "SECONDARY",
        "PROVIDER_PREV_CLOSE_FALLBACK": "SECONDARY",
        "QUOTE_CLOSE_FALLBACK": "SECONDARY",
        "SCANNER_PCT_SYNTHETIC_FALLBACK": "DEGRADED_SYNTHETIC",
        "SNAPSHOT_LAST_PRICE_FALLBACK": "WEAK",
        "REFERENCE_MISSING_HARD_FAIL": "NONE",
        "UNRESOLVED": "NONE",
    }

    def _contract_from_identity(self, identity: CandidateIdentity):
        _, Stock, Contract = safe_import_ib_insync()
        exchange = identity.exchange or "SMART"
        currency = identity.currency or "USD"
        symbol = identity.symbol or identity.local_symbol or identity.trading_class or ""
        contract = Stock(symbol, exchange, currency) if identity.sec_type in {None, "", "STK"} else Contract()
        if not hasattr(contract, "symbol"):
            contract.symbol = symbol
        contract.secType = identity.sec_type or getattr(contract, "secType", None) or "STK"
        contract.exchange = exchange
        contract.currency = currency
        if identity.con_id not in {None, 0}:
            contract.conId = int(identity.con_id)
        if identity.primary_exchange:
            contract.primaryExchange = identity.primary_exchange
        if identity.trading_class:
            contract.tradingClass = identity.trading_class
        if identity.local_symbol:
            contract.localSymbol = identity.local_symbol
        return contract

    def _qualify_history_identity(self, provider: Any, identity: CandidateIdentity) -> tuple[CandidateIdentity, bool]:
        qualify_contracts = getattr(provider, "qualifyContracts", None)
        if not callable(qualify_contracts):
            if getattr(provider, "source_name", "") != "IBKR":
                return identity, True
            print(
                f"[REFERENCE][QUALIFY_FAIL] symbol={identity.symbol} identity_key={identity.key} reason=QUALIFY_METHOD_UNAVAILABLE"
            )
            return identity, False

        contract = self._contract_from_identity(identity)
        try:
            qualified = qualify_contracts(contract)
        except Exception as exc:
            print(
                f"[REFERENCE][QUALIFY_FAIL] symbol={identity.symbol} identity_key={identity.key} reason=QUALIFY_EXCEPTION error={exc}"
            )
            return identity, False

        if not qualified or getattr(qualified[0], "conId", None) in (None, 0):
            print(
                f"[REFERENCE][QUALIFY_FAIL] symbol={identity.symbol} identity_key={identity.key} reason=INVALID_CONTRACT"
            )
            return identity, False

        contract = qualified[0]
        primary_exchange = getattr(contract, "primaryExchange", None)
        print(
            f"[REFERENCE][QUALIFIED] symbol={identity.symbol} identity_key={identity.key} conId={getattr(contract, 'conId', None)} "
            f"primaryExchange={primary_exchange} exchange={getattr(contract, 'exchange', None)}"
        )
        if primary_exchange in {None, "", "SMART"}:
            print(
                f"[REFERENCE][QUALIFIED_DEGRADED] symbol={identity.symbol} identity_key={identity.key} "
                f"conId={getattr(contract, 'conId', None)} exchange={getattr(contract, 'exchange', None)} "
                f"primaryExchange={primary_exchange} action=USE_QUALIFIED_CONTRACT_ANYWAY"
            )

        return CandidateIdentity.from_contract(contract, fallback_symbol=identity.symbol), True

    def __init__(self, cache: PersistentReferenceCache | None = None) -> None:
        self.cache = cache or PersistentReferenceCache()
        self._cycle_cache: dict[str, CanonicalReferenceResult] = {}
        self._history_attempt_by_key: dict[str, dict] = {}
        self._last_resolution_trace: dict[str, dict[str, Any]] = {}

    def reset_cycle(self) -> None:
        self._cycle_cache.clear()
        self._history_attempt_by_key.clear()
        self._last_resolution_trace.clear()

    def get_last_resolution_trace(self, identity_key: str) -> dict[str, Any]:
        return dict(self._last_resolution_trace.get(identity_key, {}))

    def _cache_keys(self, identity: CandidateIdentity, provider: Any) -> tuple[str, ...]:
        if identity.con_id not in {None, 0}:
            return (identity.key,)
        provider_ns = f"provider:{getattr(provider, 'source_name', type(provider).__name__)}"
        return tuple(f"{provider_ns}|{key}" for key in bridge_identity_keys(identity))

    def _verify_cache_hit(self, *, identity: CandidateIdentity, lookup_key: str, result_identity_key: str, source: str) -> None:
        if identity.con_id not in {None, 0} and lookup_key != identity.key:
            raise AssertionError(
                f"ConId-backed identity resolved through non-conId {source} cache key: "
                f"identity_key={identity.key} lookup_key={lookup_key}"
            )
        if identity.con_id not in {None, 0} and result_identity_key != identity.key:
            raise AssertionError(
                f"ConId-backed identity reused another instrument's {source} cache entry: "
                f"identity_key={identity.key} cached_identity_key={result_identity_key}"
            )

    def _history_contract_fields(self, identity: CandidateIdentity) -> str:
        return (
            f"symbol={identity.symbol} conId={identity.con_id} secType={identity.sec_type} "
            f"exchange={identity.exchange} primaryExchange={identity.primary_exchange} "
            f"localSymbol={identity.local_symbol} tradingClass={identity.trading_class} currency={identity.currency}"
        )

    @staticmethod
    def _ownership_guard(provider, identity):
        if getattr(provider, "source_name", "") != "IBKR":
            return None
        owner = getattr(provider, "market_data_client", None)
        factory = getattr(owner, "history_ownership_guard", None)
        return factory(identity) if callable(factory) else None

    def _guard_result(self, result, provider, identity):
        # Runtime-only owner witness: intentionally NOT a dataclass/persisted
        # field. Cache JSON remains scalar evidence, never callable authority.
        owner_guard = self._ownership_guard(provider, identity)
        guard = None
        if owner_guard is not None:
            retired = False
            def unavailable_reason():
                nonlocal retired
                reason = owner_guard.unavailable_reason()
                if reason and not retired:
                    keys = self._cache_keys(identity, provider)
                    payload = next((self.cache.get(key, trading_date=None) for key in keys
                                    if self.cache.get(key, trading_date=None) is not None), None)
                    if payload is not None:
                        if payload.get("reference_source") in {"IBKR_PREV_CLOSE", "QUOTE_CLOSE_FALLBACK",
                                "SCANNER_PCT_SYNTHETIC_FALLBACK", "SNAPSHOT_LAST_PRICE_FALLBACK"}:
                            payload = dict(payload)
                            payload.update(avg_volume_20d=None, adv20_resolved=False, adv20_end_received=False,
                                           historical_end_received=False, historical_outcome=reason, adv20_outcome=reason)
                            self.cache.put(keys, payload)
                        else:
                            self.cache.discard(keys)
                    retired = True
                return reason
            def guard():
                return unavailable_reason() is None
            guard.unavailable_reason = unavailable_reason
        object.__setattr__(result, "_history_ownership_guard", guard)
        return result

    @history_enrichment
    def resolve(
        self,
        *,
        identity: CandidateIdentity,
        provider: Any,
        session_label: str,
        current_volume: Optional[int],
        intraday_avg_volume_20d: Optional[int],
        current_last_price: Optional[float],
        rth_open_price: Optional[float],
        rth_close_price: Optional[float],
        ibkr_change_pct: Optional[float],
        persisted_pct_change: Optional[float],
        intraday_history_end_received: Optional[bool] = None,
        reuse_intraday_lookback: bool = False,
        intraday_average_daily_volume_window_days: Optional[int] = None,
    ) -> CanonicalReferenceResult:
        if (type(intraday_average_daily_volume_window_days) is not int
                or not 1 <= intraday_average_daily_volume_window_days <= 20):
            intraday_avg_volume_20d = None
        if getattr(provider, "source_name", "") == "IBKR" and intraday_history_end_received is not True:
            intraday_avg_volume_20d = None
        guard = self._ownership_guard(provider, identity)
        history_failure = guard.unavailable_reason() if guard is not None else None
        history_conflict = history_failure is not None
        if history_conflict:
            intraday_avg_volume_20d = None
            intraday_history_end_received = False
        trading_date = get_us_eastern_now().date().isoformat()
        cache_keys = self._cache_keys(identity, provider)
        for key in cache_keys:
            hit = self._cycle_cache.get(key)
            if (not history_conflict and hit is not None
                    and getattr(hit, "_adv20_completed_before", None) == trading_date
                    and (getattr(provider, "source_name", "") != "IBKR"
                                    or self._history_attempt_by_key.get(key) is history_attempt_cache())):
                self._verify_cache_hit(identity=identity, lookup_key=key, result_identity_key=hit.identity_key, source="cycle")
                print(f"[REFERENCE][CACHE_HIT] symbol={identity.symbol} identity_key={identity.key} source=cycle lookup_key={key}")
                return hit
        print(f"[REFERENCE][CACHE_MISS] symbol={identity.symbol} identity_key={identity.key} source=cycle")
        persistent_payload = None
        persistent_lookup_key = None
        if identity.con_id not in {None, 0}:
            for key in cache_keys:
                payload = self.cache.get(key, trading_date=trading_date)
                if payload is not None:
                    cached_identity_key = str(payload.get("identity_key") or "")
                    self._verify_cache_hit(identity=identity, lookup_key=key, result_identity_key=cached_identity_key, source="persistent")
                    payload = dict(payload)
                    if payload.get("adv20_completed_before") != trading_date:
                        # Old cached numbers may include today's developing bar.
                        # Keep independently usable previous-close provenance.
                        payload.update(avg_volume_20d=None, average_daily_volume_window_days=None,
                                       adv20_resolved=False, adv20_end_received=False)
                    if getattr(provider, "source_name", "") == "IBKR":
                        # Older serialized history had no end witness. Independent
                        # quote-close provenance remains usable; old history cannot.
                        if (history_conflict or payload.get("historical_end_received") is not True) and payload.get("reference_source") not in {
                            "IBKR_PREV_CLOSE", "QUOTE_CLOSE_FALLBACK",
                            "SCANNER_PCT_SYNTHETIC_FALLBACK", "SNAPSHOT_LAST_PRICE_FALLBACK",
                        }:
                            payload["reference_price"] = None
                        if history_conflict or payload.get("adv20_end_received") is not True:
                            payload["avg_volume_20d"] = None
                            payload["adv20_resolved"] = False
                    if history_conflict:
                        payload.update(historical_outcome=history_failure, historical_end_received=False,
                                       adv20_outcome=history_failure, rvol_failure_reason=history_failure)
                    if history_conflict:
                        # Remove tainted positive history, not a negative cache.
                        if _to_float(payload.get("reference_price")) is None:
                            self.cache.discard(cache_keys)
                        else:
                            self.cache.put(cache_keys, payload)
                    if _to_float(payload.get("reference_price")) is not None:
                        payload["cached_origin"] = payload.get("reference_source")
                        payload["reference_source"] = "PERSISTENT_CACHE_PREV_CLOSE"
                    persistent_payload = payload
                    persistent_lookup_key = key
                    print(f"[REFERENCE][CACHE_CANDIDATE] symbol={identity.symbol} identity_key={identity.key} source=persistent lookup_key={key}")
                    print(f"[RVOL][CACHE_CANDIDATE] symbol={identity.symbol} identity_key={identity.key} source=persistent lookup_key={key}")
                    break
            if persistent_payload is None:
                print(f"[REFERENCE][CACHE_MISS] symbol={identity.symbol} identity_key={identity.key} source=persistent")
        else:
            print(f"[REFERENCE][CACHE_MISS] symbol={identity.symbol} identity_key={identity.key} source=persistent_skipped_no_conid")

        debug_trace = bool(getattr(provider, "debug_reference_trace", False))
        history_identity, qualified_ok = self._qualify_history_identity(provider, identity)
        history_trace: dict[str, Any] = {
            "identity_key": identity.key,
            "symbol": identity.symbol,
            "qualified_ok": qualified_ok,
            "history_identity_key": history_identity.key,
            "qualified_identity": {
                "conId": history_identity.con_id,
                "secType": history_identity.sec_type,
                "exchange": history_identity.exchange,
                "primaryExchange": history_identity.primary_exchange,
                "tradingClass": history_identity.trading_class,
                "localSymbol": history_identity.local_symbol,
                "currency": history_identity.currency,
            },
            "history_attempts": [],
        }
        bars = (HistoricalDataResult(history_failure) if history_conflict else
                self._request_historical_daily_bars(
                    provider, history_identity, session_label=session_label, trace=history_trace,
                    reuse_intraday_lookback=reuse_intraday_lookback,
                ) if qualified_ok else [])
        prev_close, reference_trading_date, reference_is_previous_completed_session = self._last_completed_close(
            bars,
            current_trading_date=trading_date,
            session_label=session_label,
        )
        snapshot_reference = None
        reference_source = "REFERENCE_MISSING_HARD_FAIL"
        reference_semantics = "UNRESOLVED"
        provider_snapshot_prev_close = self._provider_snapshot_prev_close(provider, identity)
        if provider_snapshot_prev_close is not None:
            prev_close = provider_snapshot_prev_close
            reference_source = "IBKR_PREV_CLOSE" if getattr(provider, "source_name", "") == "IBKR" else "PROVIDER_PREV_CLOSE_FALLBACK"
            reference_semantics = "PREVIOUS_COMPLETED_RTH_CLOSE"
            reference_trading_date = reference_trading_date or trading_date
            reference_is_previous_completed_session = True
        elif prev_close is not None:
            reference_source = "HISTORICAL_LAST_RTH_CLOSE"
            reference_semantics = "PREVIOUS_COMPLETED_RTH_CLOSE" if reference_is_previous_completed_session else "CURRENT_SESSION_CLOSE"
        elif not history_conflict and (provider_prev_close := self._provider_prev_close_fallback(provider, history_identity)) is not None:
            prev_close = provider_prev_close
            reference_source = "PROVIDER_PREV_CLOSE_FALLBACK"
            reference_semantics = "DEGRADED_FALLBACK"
        elif (quote_close := self._quote_close_fallback(provider, identity)) is not None:
            prev_close = quote_close
            reference_source = "QUOTE_CLOSE_FALLBACK"
            reference_semantics = "DEGRADED_FALLBACK"
        elif persistent_payload is not None and _to_float(persistent_payload.get("reference_price")) is not None:
            print(
                f"[HISTORICAL][FALLBACK_USED] symbol={identity.symbol} "
                "fallback=PERSISTENT_CACHE reason=HIST_EMPTY"
            )
            result = self._result_from_cache(identity, persistent_payload, session_label, current_volume, current_last_price, rth_open_price, rth_close_price, ibkr_change_pct, persisted_pct_change)
            for alias in cache_keys:
                self._cycle_cache[alias] = result
                self._history_attempt_by_key[alias] = history_attempt_cache()
                self._last_resolution_trace[alias] = {
                    "identity_key": identity.key,
                    "symbol": identity.symbol,
                    "cache_source": "persistent",
                    "qualified_identity": {
                        "conId": result.qualified_identity.con_id,
                        "secType": result.qualified_identity.sec_type,
                        "exchange": result.qualified_identity.exchange,
                        "primaryExchange": result.qualified_identity.primary_exchange,
                        "tradingClass": result.qualified_identity.trading_class,
                        "localSymbol": result.qualified_identity.local_symbol,
                        "currency": result.qualified_identity.currency,
                    },
                    "history_attempts": history_trace.get("history_attempts", []),
                    "selected_reference_source": result.reference_source,
                    "selected_reference_price": result.reference_price,
                    "selected_adv20_source": result.adv20_source,
                    "selected_adv20": result.avg_volume_20d,
                }
            print(f"[REFERENCE][CACHE_HIT] symbol={identity.symbol} identity_key={identity.key} source=persistent lookup_key={persistent_lookup_key}")
            print(f"[RVOL][CACHE_HIT] symbol={identity.symbol} identity_key={identity.key} source=persistent lookup_key={persistent_lookup_key}")
            return self._guard_result(result, provider, identity)
        elif normalize_session_label(session_label) in {"RTH", "RTH_OPEN", "RTH_MID", "RTH_LATE"} and (
            synthetic_reference := self._scanner_pct_synthetic_fallback(current_last_price=current_last_price, ibkr_change_pct=ibkr_change_pct)
        ) is not None:
            prev_close = synthetic_reference
            reference_source = "SCANNER_PCT_SYNTHETIC_FALLBACK"
            reference_semantics = "DEGRADED_FALLBACK"
        elif (snapshot_reference := self._snapshot_reference_fallback(session_label=session_label, rth_close_price=rth_close_price, current_last_price=current_last_price)) is not None:
            prev_close = snapshot_reference
            reference_source = "SNAPSHOT_LAST_PRICE_FALLBACK"
            reference_semantics = "CURRENT_SESSION_CLOSE" if normalize_session_label(session_label) == "PRE" else "DEGRADED_FALLBACK"
        avg_volume, window_days = self._average_volume(bars)
        provider_volume = (HistoricalVolumeResult(None, None, bars) if history_conflict else
                           self._provider_adv20_fallback(provider, history_identity))
        provider_avg_volume, provider_window = provider_volume
        reference_failure_reason = None
        if reference_source == "REFERENCE_MISSING_HARD_FAIL":
            reference_failure_reason = "REFERENCE_MISSING_HARD_FAIL" if qualified_ok else "QUALIFY_FAILED"
        elif reference_source not in {"IBKR_PREV_CLOSE", "HISTORICAL_LAST_RTH_CLOSE"}:
            reference_failure_reason = "HISTORY_UNAVAILABLE" if qualified_ok else "QUALIFY_FAILED"
        adv_source = "INTRADAY_STATS" if intraday_avg_volume_20d is not None else ("IBKR_DAILY_BARS" if avg_volume is not None else ("PROVIDER_ADV20_FALLBACK" if provider_avg_volume is not None else "UNAVAILABLE"))
        resolved_avg_volume = intraday_avg_volume_20d if intraday_avg_volume_20d is not None else (avg_volume if avg_volume is not None else provider_avg_volume)
        resolved_window_days = (intraday_average_daily_volume_window_days if intraday_avg_volume_20d is not None
                                else (window_days if window_days is not None else provider_window))
        rvol_failure_reason = None if resolved_avg_volume is not None else "ADV20_UNAVAILABLE"
        if reference_source == "PERSISTENT_CACHE_PREV_CLOSE":
            reference_semantics = str(reference_semantics or payload.get("reference_semantics") or "DEGRADED_FALLBACK")
        if current_last_price is not None and prev_close is not None and normalize_session_label(session_label) in {"RTH", "RTH_OPEN", "RTH_MID", "RTH_LATE"} and abs(float(prev_close) - float(current_last_price)) < 1e-9:
            if reference_semantics != "PREVIOUS_COMPLETED_RTH_CLOSE":
                reference_semantics = "DEGRADED_FALLBACK"
                reference_is_previous_completed_session = False
        if debug_trace:
            print(
                "[REFERENCE][TRACE] "
                f"symbol={identity.symbol} session={normalize_session_label(session_label)} "
                f"qualified_ok={qualified_ok} history_identity={history_identity.key} "
                f"last={current_last_price} volume={current_volume} intraday_adv20={intraday_avg_volume_20d} "
                f"rth_open={rth_open_price} rth_close={rth_close_price} ibkr_change_pct={ibkr_change_pct} "
                f"selected_reference_source={reference_source} selected_reference={prev_close} reference_semantics={reference_semantics} "
                f"reference_trading_date={reference_trading_date} selected_adv20_source={adv_source} selected_adv20={resolved_avg_volume}"
            )
        if bars:
            print(
                f"[REFERENCE][HISTORICAL_RESULT] symbol={identity.symbol} identity_key={identity.key} "
                f"bar_count={len(bars)} first_bar_date={bars[0].trading_date} last_bar_date={bars[-1].trading_date} "
                f"found={prev_close is not None} value={prev_close} window_days={window_days} selected_source={reference_source}"
            )
            print(
                f"[RVOL][HISTORICAL_RESULT] symbol={identity.symbol} identity_key={identity.key} avg_volume_20d={resolved_avg_volume} window_days={resolved_window_days}"
            )
        else:
            print(
                f"[REFERENCE][FAIL] symbol={identity.symbol} identity_key={identity.key} reason=HISTORY_UNAVAILABLE_ZERO_BARS selected_source={reference_source}"
            )
            print(f"[RVOL][FAIL] symbol={identity.symbol} identity_key={identity.key} reason={rvol_failure_reason}")

        payload = {
            "historical_outcome": bars.status if isinstance(bars, HistoricalDataResult) else None,
            "historical_end_received": bars.end_received if isinstance(bars, HistoricalDataResult) else None,
            "adv20_outcome": ("COMPLETE_BARS" if intraday_history_end_received is True and intraday_avg_volume_20d is not None else
                              (bars.status if isinstance(bars, HistoricalDataResult) and avg_volume is not None else
                               (provider_volume.history.status if isinstance(provider_volume, HistoricalVolumeResult) else None))),
            "adv20_end_received": ((intraday_history_end_received is True and intraday_avg_volume_20d is not None)
                                    or (isinstance(bars, HistoricalDataResult) and bars.completed and avg_volume is not None)
                                    or (isinstance(provider_volume, HistoricalVolumeResult) and provider_volume.history.completed and provider_avg_volume is not None)),
            "identity_key": identity.key,
            "symbol": identity.symbol,
            "reference_price": prev_close,
            "reference_label": "LAST_RTH_CLOSE",
            "reference_source": reference_source,
            "reference_resolved": prev_close is not None,
            "asof_trading_date": reference_trading_date or (bars[-1].trading_date if bars else None),
            "reference_semantics": reference_semantics,
            "reference_trading_date": reference_trading_date,
            "reference_is_previous_completed_session": bool(reference_is_previous_completed_session),
            "cache_trading_date": trading_date,
            "avg_volume_20d": resolved_avg_volume,
            "average_daily_volume_window_days": resolved_window_days,
            "adv20_source": adv_source,
            "adv20_resolved": resolved_avg_volume is not None,
            "adv20_completed_before": trading_date,
            "resolved_at_utc": datetime.now(timezone.utc).isoformat(),
            "aliases": [] if identity.con_id not in {None, 0} else list(identity.aliases),
            "history_lookup_key_used": history_identity.key if bars else None,
            "reference_failure_reason": reference_failure_reason,
            "rvol_failure_reason": rvol_failure_reason,
            "reference_degraded": reference_source in {"PERSISTENT_CACHE_PREV_CLOSE", "PROVIDER_PREV_CLOSE_FALLBACK", "QUOTE_CLOSE_FALLBACK", "SCANNER_PCT_SYNTHETIC_FALLBACK", "SNAPSHOT_LAST_PRICE_FALLBACK"} or reference_semantics == "DEGRADED_FALLBACK",
            "reference_synthetic": reference_source == "SCANNER_PCT_SYNTHETIC_FALLBACK",
        }
        history_trace.update(
            {
                "selected_reference_source": reference_source,
                "selected_reference_price": prev_close,
                "selected_adv20_source": adv_source,
                "selected_adv20": resolved_avg_volume,
                "reference_semantics": reference_semantics,
                "reference_trading_date": reference_trading_date,
                "reference_is_previous_completed_session": bool(reference_is_previous_completed_session),
                "reference_failure_reason": reference_failure_reason,
                "rvol_failure_reason": rvol_failure_reason,
            }
        )
        if (prev_close is not None or resolved_avg_volume is not None) and identity.con_id not in {None, 0}:
            self.cache.put(cache_keys, payload)
            print(f"[REFERENCE][PERSIST] symbol={identity.symbol} identity_key={identity.key} path={self.cache.path} keys={cache_keys}")
        result = self._result_from_cache(history_identity if qualified_ok else identity, payload, session_label, current_volume, current_last_price, rth_open_price, rth_close_price, ibkr_change_pct, persisted_pct_change)
        if normalize_session_label(session_label) in {"OVN", "WEEKEND", "HOLIDAY"}:
            # Preserve the non-dataclass ADV20 date witness while enriching
            # this freshly constructed result, before publishing it to the cache.
            for field_name, value in _completed_display(bars, get_us_eastern_now()).items():
                object.__setattr__(result, field_name, value)
        for key in cache_keys:
            self._cycle_cache[key] = result
            self._history_attempt_by_key[key] = history_attempt_cache()
            self._last_resolution_trace[key] = dict(history_trace)
        return self._guard_result(result, provider, identity)

    def _snapshot_reference_fallback(self, *, session_label: str, rth_close_price: Optional[float], current_last_price: Optional[float]) -> Optional[float]:
        if normalize_session_label(session_label) != "PRE":
            return None
        if rth_close_price is not None:
            print(f"[REFERENCE][SNAPSHOT_FALLBACK] session=PRE source=last_close_tick value={rth_close_price}")
            return float(rth_close_price)
        if current_last_price is not None:
            print(f"[REFERENCE][SNAPSHOT_FALLBACK] session=PRE source=last value={current_last_price}")
            return float(current_last_price)
        return None

    def _request_historical_daily_bars(self, provider: Any, identity: CandidateIdentity, *, session_label: str, trace: dict[str, Any] | None = None, reuse_intraday_lookback: bool = False) -> list[HistoricalDailyBar]:
        get_bars = getattr(provider, "get_daily_bars", None)
        if callable(get_bars) and _has_concrete_method(provider, "get_daily_bars"):
            print(
                f"[REFERENCE][HISTORICAL_REQUEST] identity_key={identity.key} source=provider_daily_bars "
                f"{self._history_contract_fields(identity)}"
            )
            # Match the READ_ONLY scanner's ADV20 request. The history owner
            # still enforces exact contract, parameters, epoch and attempt scope.
            provider_lookback = getattr(provider, "adv20_lookback_days", 20)
            if type(provider_lookback) is not int or provider_lookback not in (20, 35):
                provider_lookback = 20
            days = provider_lookback if reuse_intraday_lookback else 25
            if provider_lookback == 35 and normalize_session_label(session_label) in {"OVN", "WEEKEND", "HOLIDAY"}:
                days = provider_lookback
            primary_kwargs = {"lookback_days": days}
            print(
                f"[REFERENCE][HISTORICAL_REQUEST_PARAMS] identity_key={identity.key} attempt=primary "
                f"useRTH=True endDateTime='' durationStr={days} D"
            )
            raw = get_bars(identity, **primary_kwargs)
            bars = self._normalize_bars(historical_result(raw) if getattr(provider, "source_name", "") == "IBKR" else raw)
            if trace is not None:
                trace.setdefault("history_attempts", []).append(
                    {
                        "attempt": "primary",
                        "params": {"useRTH": True, "endDateTime": "", "durationStr": f"{days} D"},
                        "raw_bar_count": len(bars),
                        "outcome": bars.status if isinstance(bars, HistoricalDataResult) else "NON_BROKER_PROVIDER",
                        "end_received": bars.end_received if isinstance(bars, HistoricalDataResult) else None,
                    }
                )
            print(
                f"[REFERENCE][HISTORICAL_ATTEMPT_RESULT] identity_key={identity.key} attempt=primary "
                f"raw_bar_count={len(bars)} normalized_bar_count={len(bars)}"
            )
            history = bars if isinstance(bars, HistoricalDataResult) else None
            if not bars and (history is None or (history.completed and history.status == "COMPLETE_EMPTY" and not history.fallback_attempted)):
                explicit_end = f"{date.today().strftime('%Y%m%d')} 09:29:59 US/Eastern"
                print(
                    f"[REFERENCE][HISTORICAL_RETRY] identity_key={identity.key} reason=ZERO_BARS_RTH_PRIMARY "
                    f"retry_useRTH=False endDateTime='{explicit_end}'"
                )
                try:
                    raw = get_bars(identity, lookback_days=days, use_rth=False, end_datetime=explicit_end)
                    bars = self._normalize_bars(historical_result(raw) if getattr(provider, "source_name", "") == "IBKR" else raw)
                except TypeError:
                    print(
                        f"[REFERENCE][HISTORICAL_RETRY_UNSUPPORTED] identity_key={identity.key} "
                        "provider_signature_missing_use_rth_or_end_datetime=True"
                    )
                    bars = []
                if trace is not None:
                    trace.setdefault("history_attempts", []).append(
                        {
                            "attempt": "retry_useRTH_false",
                            "params": {"useRTH": False, "endDateTime": explicit_end, "durationStr": f"{days} D"},
                            "raw_bar_count": len(bars),
                        }
                    )
                print(
                    f"[REFERENCE][HISTORICAL_ATTEMPT_RESULT] identity_key={identity.key} attempt=retry_useRTH_false "
                    f"raw_bar_count={len(bars)} normalized_bar_count={len(bars)}"
                )
            if bars:
                print(
                    f"[REFERENCE][HISTORICAL_RESPONSE] identity_key={identity.key} bar_count={len(bars)} "
                    f"first_bar_date={bars[0].trading_date} last_bar_date={bars[-1].trading_date}"
                )
            else:
                print(
                    f"[REFERENCE][HISTORICAL_RESPONSE] identity_key={identity.key} bar_count=0 "
                    f"fail_reason={bars.status if isinstance(bars, HistoricalDataResult) else 'ZERO_BARS_RETURNED'}"
                )
                print(
                    f"[REFERENCE][ZERO_BARS_DEBUG] symbol={identity.symbol} conId={identity.con_id} exchange={identity.exchange} "
                    f"primaryExchange={identity.primary_exchange} tradingClass={identity.trading_class} localSymbol={identity.local_symbol}"
                )
            return bars
        prev_close = getattr(provider, "get_previous_rth_close", None)
        avg_volume = getattr(provider, "get_average_daily_volume", None)
        legacy_prev_close = getattr(provider, "get_prev_close", None)
        legacy_intraday = getattr(provider, "get_intraday_stats", None)
        synthetic: list[HistoricalDailyBar] = []
        if callable(prev_close) and _has_concrete_method(provider, "get_previous_rth_close"):
            print(
                f"[REFERENCE][HISTORICAL_REQUEST] identity_key={identity.key} source=provider_prev_close "
                f"{self._history_contract_fields(identity)}"
            )
            value = prev_close(identity)
        elif callable(legacy_prev_close):
            print(
                f"[REFERENCE][HISTORICAL_REQUEST] identity_key={identity.key} source=legacy_prev_close "
                f"{self._history_contract_fields(identity)}"
            )
            value = legacy_prev_close(identity.symbol)
        else:
            value = None
        if value is not None:
            synthetic.append(HistoricalDailyBar(trading_date=date.today().isoformat(), close=float(value), volume=None))
        if callable(avg_volume) and _has_concrete_method(provider, "get_average_daily_volume"):
            print(
                f"[REFERENCE][HISTORICAL_REQUEST] identity_key={identity.key} source=provider_avg_volume "
                f"{self._history_contract_fields(identity)}"
            )
            avg, window = avg_volume(identity, window=20)
        elif callable(legacy_intraday):
            print(
                f"[REFERENCE][HISTORICAL_REQUEST] identity_key={identity.key} source=legacy_intraday_stats "
                f"{self._history_contract_fields(identity)}"
            )
            stats = legacy_intraday(identity.symbol)
            avg = getattr(stats, "average_daily_volume_20d", None)
            window = getattr(stats, "average_daily_volume_window_days", None)
        else:
            avg, window = None, None
        if avg is not None:
            synthetic.extend(HistoricalDailyBar(trading_date=f"window-{idx}", close=None, volume=int(avg)) for idx in range(window or 20))
        if synthetic:
            print(
                f"[REFERENCE][HISTORICAL_RESPONSE] identity_key={identity.key} bar_count={len(synthetic)} "
                f"first_bar_date={synthetic[0].trading_date} last_bar_date={synthetic[-1].trading_date}"
            )
        else:
            print(
                f"[REFERENCE][HISTORICAL_RESPONSE] identity_key={identity.key} bar_count=0 fail_reason=NO_HISTORY_METHODS"
            )
        return synthetic


    def _provider_snapshot_prev_close(self, provider: Any, identity: CandidateIdentity) -> Optional[float]:
        if getattr(provider, "source_name", "") != "IBKR":
            return None
        get_quote = getattr(provider, "get_quote", None)
        if not callable(get_quote):
            return None
        try:
            quote = get_quote(identity.symbol)
        except Exception:
            return None
        value = _to_float(getattr(quote, "close", None))
        if value is not None:
            print(f"[REFERENCE][SNAPSHOT_PREV_CLOSE] symbol={identity.symbol} identity_key={identity.key} value={value}")
        return value

    def _provider_prev_close_fallback(self, provider: Any, identity: CandidateIdentity) -> Optional[float]:
        prev_close = getattr(provider, "get_previous_rth_close", None)
        if callable(prev_close):
            value = prev_close(identity)
            if value is not None:
                return float(value)
        legacy_prev_close = getattr(provider, "get_prev_close", None)
        if callable(legacy_prev_close):
            value = legacy_prev_close(identity.symbol)
            if value is not None:
                return float(value)
        return None

    def _quote_close_fallback(self, provider: Any, identity: CandidateIdentity) -> Optional[float]:
        get_quote = getattr(provider, "get_quote", None)
        if not callable(get_quote):
            return None
        try:
            quote = get_quote(identity.symbol)
        except Exception:
            return None
        value = _to_float(getattr(quote, "close", None))
        if value is not None:
            print(f"[REFERENCE][QUOTE_CLOSE_FALLBACK] symbol={identity.symbol} identity_key={identity.key} value={value}")
        return value

    def _provider_adv20_fallback(self, provider: Any, identity: CandidateIdentity) -> tuple[Optional[int], Optional[int]]:
        avg_volume = getattr(provider, "get_average_daily_volume", None)
        if callable(avg_volume):
            try:
                resolved = avg_volume(identity, window=20)
            except Exception:
                return None, None
            if getattr(provider, "source_name", "") == "IBKR" and not isinstance(resolved, HistoricalVolumeResult):
                return HistoricalVolumeResult(None, None, HistoricalDataResult("UNVERIFIED"))
            if not isinstance(resolved, (tuple, HistoricalVolumeResult)) or len(resolved) != 2:
                return None, None
            avg, window = resolved
            if isinstance(resolved, HistoricalVolumeResult):
                avg, window = (average_daily_bar_volume(resolved.history, 20, now=get_us_eastern_now())
                               if resolved.history.completed else (None, None))
                return replace(resolved, average=avg, window=window)
            return _to_int(avg), _to_int(window)
        return None, None

    def _scanner_pct_synthetic_fallback(self, *, current_last_price: Optional[float], ibkr_change_pct: Optional[float]) -> Optional[float]:
        price = _to_float(current_last_price)
        pct = _to_float(ibkr_change_pct)
        if price is None or pct is None or pct <= -100:
            return None
        base = price / (1.0 + (pct / 100.0))
        return round(base, 4) if base > 0 else None

    def _normalize_bars(self, bars: Any) -> list[HistoricalDailyBar]:
        normalized: list[HistoricalDailyBar] = []
        for bar in bars or []:
            dt = getattr(bar, "date", None) or getattr(bar, "trading_date", None) or getattr(bar, "time", None)
            normalized.append(HistoricalDailyBar(str(dt), _to_float(getattr(bar, "close", None)), getattr(bar, "volume", None)))
        return replace(bars, bars=tuple(normalized)) if isinstance(bars, HistoricalDataResult) else normalized

    def _last_completed_close(
        self,
        bars: list[HistoricalDailyBar],
        *,
        current_trading_date: str,
        session_label: str,
    ) -> tuple[Optional[float], Optional[str], bool]:
        normalized_session = normalize_session_label(session_label)
        current_date_value = _parse_trading_date(current_trading_date)
        now = get_us_eastern_now()
        current_trading_day = now.date()
        eligible: list[tuple[HistoricalDailyBar, Optional[date]]] = []
        for bar in bars:
            if bar.close is None:
                continue
            eligible.append((bar, _parse_trading_date(bar.trading_date)))
        if not eligible:
            print(
                f"[REFERENCE_FILTER] total_bars={len(bars)} filtered_bars=0 current_day={current_trading_day.isoformat()}"
            )
            return None, None, False

        valid_bars = [
            (bar, bar_date)
            for bar, bar_date in eligible
            if bar_date is not None and bar_date < current_trading_day
        ]
        print(
            f"[REFERENCE_FILTER] total_bars={len(eligible)} filtered_bars={len(valid_bars)} current_day={current_trading_day.isoformat()}"
        )
        if normalized_session in {"PRE", "RTH", "RTH_OPEN", "RTH_MID", "RTH_LATE"}:
            expected = previous_valid_trading_day(now)
            matches = [bar for bar, day in valid_bars if day == expected]
            if len(matches) == 1:
                return matches[0].close, matches[0].trading_date, True
            # Retain an older observation for diagnostics only. Never promote
            # the developing bar, an ambiguous session or a weekend row.
            if valid_bars:
                bar, _ = max(valid_bars, key=lambda pair: pair[1])
                return bar.close, bar.trading_date, False
            return None, None, False
        if valid_bars:
            last_completed_bar, _last_completed_bar_date = valid_bars[-1]
            return last_completed_bar.close, last_completed_bar.trading_date, True

        if normalized_session not in {"RTH", "RTH_OPEN", "RTH_MID", "RTH_LATE"}:
            for bar, bar_date in reversed(eligible):
                if bar_date is None:
                    continue
                is_previous = bool(bar_date is not None and current_date_value is not None and bar_date < current_date_value)
                return bar.close, bar.trading_date, is_previous

        return None, None, False

    def _average_volume(self, bars: list[HistoricalDailyBar], preferred_window: int = 20) -> tuple[Optional[int], Optional[int]]:
        return average_daily_bar_volume(bars, preferred_window, now=get_us_eastern_now())

    def _result_from_cache(self, identity: CandidateIdentity, payload: dict[str, Any], session_label: str, current_volume: Optional[int], current_last_price: Optional[float], rth_open_price: Optional[float], rth_close_price: Optional[float], ibkr_change_pct: Optional[float], persisted_pct_change: Optional[float]) -> CanonicalReferenceResult:
        pct_payload = compute_session_aligned_pct_change(
            session_label=normalize_session_label(session_label),
            cur_last=current_last_price,
            ref_close_rth=_to_float(payload.get("reference_price")),
            rth_open_price=rth_open_price,
            rth_close_price=rth_close_price,
            ibkr_change_pct=ibkr_change_pct,
            persisted_pct_change=persisted_pct_change,
        )
        avg_volume_20d = _to_int(payload.get("avg_volume_20d"))
        phase_payload = compute_phase_aware_rvol(session_label=session_label, session_volume=current_volume, avg_volume_20d=avg_volume_20d)
        rvol_discovery = compute_scanner_rvol(session_label=session_label, session_volume=current_volume, avg_volume_20d=avg_volume_20d, persisted_rvol=None)
        closed = normalize_session_label(session_label) in {"OVN", "WEEKEND", "HOLIDAY"}
        reference_source = str(payload.get("reference_source") or "UNRESOLVED")
        cache_hit = bool(payload.get("cache_trading_date"))
        reference_quality_tier = self.REFERENCE_QUALITY_BY_SOURCE.get(reference_source, "NONE")
        continuity_usable_reference = reference_source != "UNRESOLVED"
        reference_semantics = str(payload.get("reference_semantics") or "UNRESOLVED")
        reference_is_previous_completed_session = bool(payload.get("reference_is_previous_completed_session"))
        qualification_usable_reference = reference_source in {"IBKR_PREV_CLOSE", "HISTORICAL_LAST_RTH_CLOSE", "PERSISTENT_CACHE_PREV_CLOSE"}
        if cache_hit and reference_source == "IBKR_PREV_CLOSE":
            continuity_usable_reference = True
            qualification_usable_reference = True
        if reference_source in {"PROVIDER_PREV_CLOSE_FALLBACK", "QUOTE_CLOSE_FALLBACK"}:
            qualification_usable_reference = True
        execution_usable_reference = reference_source in {"IBKR_PREV_CLOSE", "HISTORICAL_LAST_RTH_CLOSE", "PERSISTENT_CACHE_PREV_CLOSE", "PROVIDER_PREV_CLOSE_FALLBACK", "QUOTE_CLOSE_FALLBACK"}
        if cache_hit and reference_source == "IBKR_PREV_CLOSE":
            execution_usable_reference = True
        if reference_semantics != "PREVIOUS_COMPLETED_RTH_CLOSE" and normalize_session_label(session_label) in {"RTH", "RTH_OPEN", "RTH_MID", "RTH_LATE"}:
            qualification_usable_reference = False
            execution_usable_reference = False
        # Cached historical values must satisfy the same session contract
        # as fresh bars, including entries written by earlier versions.
        # A same-day IBKR close tick has no historical bar date of its own.
        cached_snapshot = (reference_source == "PERSISTENT_CACHE_PREV_CLOSE"
                           and payload.get("cached_origin") == "IBKR_PREV_CLOSE"
                           and payload.get("cache_trading_date") == get_us_eastern_now().date().isoformat()
                           and reference_semantics == "PREVIOUS_COMPLETED_RTH_CLOSE"
                           and payload.get("reference_is_previous_completed_session") is True)
        invalid_history = (reference_source in {"HISTORICAL_LAST_RTH_CLOSE", "PERSISTENT_CACHE_PREV_CLOSE"}
                and not cached_snapshot
                and normalize_session_label(session_label) in {"PRE", "RTH", "RTH_OPEN", "RTH_MID", "RTH_LATE"}
                and (payload.get("reference_is_previous_completed_session") is not True
                     or reference_semantics != "PREVIOUS_COMPLETED_RTH_CLOSE"
                     or _parse_trading_date(payload.get("reference_trading_date"))
                     != previous_valid_trading_day(get_us_eastern_now())))
        if invalid_history:
            qualification_usable_reference = execution_usable_reference = False
            reference_is_previous_completed_session = False
            if reference_semantics == "PREVIOUS_COMPLETED_RTH_CLOSE":
                reference_semantics = "DEGRADED_FALLBACK"
        result = CanonicalReferenceResult(
            identity_key=identity.key,
            symbol=identity.symbol,
            qualified_identity=identity,
            reference_price=_to_float(payload.get("reference_price")),
            reference_label=str(payload.get("reference_label") or "LAST_RTH_CLOSE"),
            reference_source=reference_source,
            reference_quality_tier=reference_quality_tier,
            reference_resolved=bool(payload.get("reference_resolved")),
            continuity_usable_reference=continuity_usable_reference,
            qualification_usable_reference=qualification_usable_reference,
            execution_usable_reference=execution_usable_reference,
            reference_asof_trading_date=payload.get("asof_trading_date"),
            reference_semantics=reference_semantics,
            reference_trading_date=payload.get("reference_trading_date") or payload.get("asof_trading_date"),
            reference_is_previous_completed_session=reference_is_previous_completed_session,
            avg_volume_20d=avg_volume_20d,
            average_daily_volume_window_days=_to_int(payload.get("average_daily_volume_window_days")),
            adv20_source=str(payload.get("adv20_source") or "UNRESOLVED"),
            adv20_resolved=bool(payload.get("adv20_resolved")),
            expected_phase_volume=None if closed else phase_payload.expected_phase_volume,
            rvol_discovery=None if closed else rvol_discovery,
            rvol_phase=None if closed else phase_payload.rvol_phase,
            history_lookup_key_used=payload.get("history_lookup_key_used"),
            reference_failure_reason=payload.get("reference_failure_reason"),
            rvol_failure_reason=payload.get("rvol_failure_reason"),
            reference_degraded=bool(payload.get("reference_degraded")) or invalid_history or (normalize_session_label(session_label) in {"RTH", "RTH_OPEN", "RTH_MID", "RTH_LATE"} and reference_semantics != "PREVIOUS_COMPLETED_RTH_CLOSE"),
            reference_synthetic=bool(payload.get("reference_synthetic")),
            historical_outcome=payload.get("historical_outcome"),
            historical_end_received=payload.get("historical_end_received"),
            adv20_outcome=payload.get("adv20_outcome"),
        )
        object.__setattr__(result, "_adv20_completed_before", payload.get("adv20_completed_before"))
        return result


def _to_float(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None



def _has_concrete_method(obj: Any, name: str) -> bool:
    return name in getattr(type(obj), "__dict__", {})

def _to_int(value: Any) -> Optional[int]:
    try:
        if value is None:
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def resolve_reference_bundle(*, session_label: str | None, reference_price: Optional[float], reference_label: Optional[str], pct_change: Optional[float], pct_source: Optional[str], gap_pct: Optional[float], gap_source: Optional[str]) -> ResolvedReferenceBundle:
    session = normalize_session_label(session_label or "")
    prep_only = session in {"CLOSED", "WEEKEND", "OVN", "AH"}
    context_status = "prep_context" if prep_only else "live_candidate"
    execution_ready = session in {"PRE", "RTH", "RTH_OPEN", "RTH_MID", "RTH_LATE"}
    return ResolvedReferenceBundle(
        reference_price=reference_price,
        reference_label=reference_label or "LAST_RTH_CLOSE",
        pct_change_resolved=pct_change,
        gap_pct_resolved=gap_pct if gap_pct is not None else pct_change,
        pct_source=pct_source or ("PREP_CONTEXT" if prep_only else "LIVE_OR_IBKR"),
        gap_source=gap_source or ("SESSION_OPEN_VS_REF" if execution_ready else "PREP_CONTEXT"),
        context_status=context_status,
        execution_ready=execution_ready,
        prep_only=prep_only,
    )

def get_us_eastern_now() -> datetime:
    return datetime.now(NY_TZ)


def _parse_trading_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    text = text.replace("/", "-")
    candidates = [text, text[:10]]
    for candidate in candidates:
        try:
            if len(candidate) == 8 and candidate.isdigit():
                return datetime.strptime(candidate, "%Y%m%d").date()
            return date.fromisoformat(candidate)
        except ValueError:
            continue
    return None
