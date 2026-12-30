"""Engine 1 daily RVOL for the isolated Ross73 observer. Never a broker receipt.

One book per connection. In the measured 9.81 profile, tick 8 counts shares
and the prior daily bars contain floor(shares / 100). Never guess an exact
share count from truncated lots or use a partial session as the denominator.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from threading import RLock
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
PROFILE = "ROSS73_DAILY_V1"
LEGACY = "9.81.1.post1"
_active = None


def _key(symbol, con_id):
    if type(symbol) is str and symbol and type(con_id) is int and 0 < con_id < 2**31-1:
        return symbol, con_id
    return None


def _count(value):
    if type(value) in (int, float) and 0 <= value < 10**16 and int(value) == value:
        return int(value)
    return None


def _band(value):
    return "STANDARD" if value >= 5 else "FLEXIBLE" if value >= 2 else "BELOW"


def _unknown(source):
    return dict(source=source, rvol=None, rvol_upper=None, adv=None,
                adv_lower=None, rvol_band="UNKNOWN", volume=None, age_s=None)


class VolumeBook:
    def __init__(self, prior_sessions, exact_lookup=None):
        self.sessions = prior_sessions
        self.lookup = exact_lookup
        self.lock = RLock()
        self.requests = {}
        self.history = {}
        self.volume = {}

    def record(self, event):
        kind = event.get("kind")
        if kind not in ("request", "history", "history_end", "quote"):
            return
        if kind == "quote" and event.get("tick") != 8:
            return
        rid = event.get("request_id")
        if type(rid) is not int or rid < 0:
            return
        at = datetime.fromisoformat(event["utc"])
        if at.utcoffset() is None:
            raise ValueError("timestamp must be aware")
        day = at.astimezone(NY).date()
        key = _key(event.get("symbol"), event.get("con_id"))
        with self.lock:
            if kind == "request":
                if rid in self.requests or key is None:
                    self.requests[rid] = None
                    return
                method = event.get("method")
                if method == "reqMktData":
                    self.requests[rid] = (key, day, at, None)
                elif (method == "reqHistoricalData" and event.get("bar_size") == "1 day"
                      and event.get("what") == "TRADES" and event.get("use_rth") == 1):
                    self.requests[rid] = (key, day, at, {})
                else:
                    self.requests[rid] = None
                return
            req = self.requests.get(rid)
            if not req:
                return
            if req[:2] != (key, day) or at < req[2]:
                self.requests[rid] = None
                return
            bars = req[3]
            if kind == "quote":
                if (bars is not None or event.get("callback") != "tickSize"
                        or event.get("market_data_type") != 1):
                    return
                value = _count(event.get("value"))
                if not value:
                    return
                old = self.volume.get((key, day))
                if old and at < old[0]:
                    return
                # A downward correction creates an interval. Retain both ends.
                self.volume[key, day] = (at, value, max(value, old[2] if old else value))
            elif bars is not None:
                if kind == "history":
                    date = event.get("bar_time")
                    count = _count(event.get("volume"))
                    if type(date) is not str or date in bars or count is None or len(bars) >= 40:
                        self.requests[rid] = None
                        return
                    bars[date] = count
                    self.requests[rid] = (key, day, at, bars)
                else:
                    self.requests[rid] = None
                    if event.get("accepted", True) is not True:
                        return
                    dates = self.sessions(day)
                    if len(dates) == len(set(dates)) == 20 and set(dates) <= bars.keys():
                        total = sum(bars[d] for d in dates)
                        self.history[key, day] = (at, Decimal(total) * 100 / 20)

    def measure(self, symbol, con_id, at):
        if at.utcoffset() is None:
            raise ValueError("timestamp must be aware")
        day = at.astimezone(NY).date()
        key = _key(symbol, con_id)
        if key is None:
            return _unknown("IDENTITY")
        with self.lock:
            tick = self.volume.get((key, day))
            history = self.history.get((key, day))
        if not tick or tick[0] > at:
            return _unknown("NO_CUMULATIVE")
        raw = history[1] if history and history[0] <= at else None
        exact = self.lookup(symbol, con_id, self.sessions(day), at) if self.lookup else None
        if exact is not None:
            try:
                exact = Decimal(str(exact))
            except (InvalidOperation, ValueError):
                return _unknown("INVALID_ADV")
            if not exact.is_finite() or not 0 < exact < 10**16:
                return _unknown("INVALID_ADV")
            if raw is not None and not raw <= exact < raw + 100:
                return _unknown("UNIT_CONFLICT")
            low = high = exact
            source = "MDC_SHARES"
        elif raw:
            low, high = raw, raw + 100
            source = "ROSS73_LOT_BOUND"
        else:
            return _unknown("NO_ADV")
        lower, upper = Decimal(tick[1]) / high, Decimal(tick[2]) / low
        band = _band(lower)
        floor = 100_000 if (at.astimezone(NY).hour, at.astimezone(NY).minute) < (9, 30) else 1_000_000
        if band != _band(upper) or tick[1] < floor <= tick[2]:
            return _unknown("THRESHOLD_UNCERTAIN")
        return dict(source=source, adv=float(high), adv_lower=float(low),
                    rvol=float(lower), rvol_upper=float(upper), rvol_band=band,
                    volume=tick[1], age_s=(at-tick[0]).total_seconds())


def install(book, phase, *, sdk, endpoint):
    """Called only from the guarded, single-worker READ_ONLY process."""
    global _active
    if _active is not None or endpoint != ("127.0.0.1", 7497, 73, "READ_ONLY"):
        raise RuntimeError("Unexpected observer scope")
    _active = (book, phase, sdk)


def project(context, *, read_only, now=None):
    """Project the daily discovery metric without modifying strict authority inputs."""
    if _active is None or not read_only:
        return
    book, phase, sdk = _active
    now = now or datetime.now(timezone.utc)
    label = phase(now)
    if sdk != LEGACY:
        result = _unknown("UNMEASURED_SDK")
    elif label not in ("PRE", "RTH", "AH"):
        result = _unknown("OUTSIDE_SESSION")
    elif context.get("con_id_is_synthetic") or context.get("instrument_type") != "STK" or context.get("currency") != "USD":
        result = _unknown("IDENTITY")
    else:
        result = book.measure(context.get("symbol"), context.get("con_id"), now)
    result.update(calculated=now.isoformat(), phase=label)
    flags = context.setdefault("data_quality_flags", [])
    if "VOLUME_UNVERIFIED_READ_ONLY_DIAGNOSTIC" not in flags:
        flags.append("VOLUME_UNVERIFIED_READ_ONLY_DIAGNOSTIC")
    value = result["rvol"]
    context.update(readonly_rvol=result, scanner_rvol=value, rvol=value, rvol_discovery=value,
                   rvol_phase=None, relative_volume=value, time_normalized_rvol=None,
                   persisted_rvol=None, expected_phase_volume=None, phase_volume_ratio=None,
                   rvol_method=PROFILE, scanner_rvol_source=result["source"],
                   rvol_baseline="PRIOR_20_RTH_SESSIONS", expected_volume_source=result["source"],
                   rvol_status="RESOLVED" if value is not None else "UNKNOWN",
                   rvol_failure_reason=None if value is not None else result["source"],
                   degraded_rvol_gate_bypass=False, execution_eligible=False)
