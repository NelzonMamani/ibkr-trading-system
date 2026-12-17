"""Native cumulative stock volume and the Ross PAPER entry volume gate."""

from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from math import isfinite
import os
from zoneinfo import ZoneInfo

from src.domain.quote_freshness import quote_time_rejection
from src.ibkr.sdk_profile import SUPPORTED_DIAGNOSTIC_SDKS

VERIFIED_SHARE_UNIT = "SHARES"
READ_ONLY_VOLUME_DIAGNOSTIC = "VOLUME_UNVERIFIED_READ_ONLY_DIAGNOSTIC"
SHARE_UNIT_SOURCE = "TWS_WATCHLIST_SHARE_COMPARISON"
_IBKR_UNSET_DECIMAL = 2**127 - 1
US_PRIMARY_EXCHANGES = frozenset({
    "NYSE", "NASDAQ", "ISLAND", "AMEX", "NYSEAMERICAN", "ARCA", "NYSEARCA",
    "BATS", "CBOE", "IEX", "MEMX", "LTSE", "NASDAQ.NMS", "NASDAQ.NGM", "NASDAQ.NCM",
})


def native_stock_volume_rejection(evidence, *, client_id=None, connection_epoch=None,
                                  con_id=None, symbol=None, now=None):
    """Check callback ownership and freshness independently from unit evidence."""
    if not isinstance(evidence, Mapping):
        return "ROSS_VOLUME_EVIDENCE_MISSING"
    if (evidence.get("source") != "IBKR_NATIVE_TICK_SIZE"
            or not isinstance(evidence.get("sdk_distribution"), str)
            or evidence.get("sdk_distribution") not in SUPPORTED_DIAGNOSTIC_SDKS
            or evidence.get("session_basis") != "IBKR_CURRENT_TRADING_DAY_CUMULATIVE"
            or evidence.get("security_type") != "STK" or evidence.get("currency") != "USD"
            or not isinstance(evidence.get("primary_exchange"), str)
            or evidence.get("primary_exchange") not in US_PRIMARY_EXCHANGES):
        return "ROSS_VOLUME_SOURCE_UNSUPPORTED"
    if (evidence.get("market_data_status") != "LIVE" or evidence.get("tick_type") != 8
            or evidence.get("mixed_volume_tick_types") or evidence.get("nonlive_type_observed")
            or evidence.get("broker_error_observed")):
        return "ROSS_VOLUME_DATA_NOT_LIVE"
    if (any(type(evidence.get(field)) is not int or evidence[field] < minimum
            for field, minimum in (("con_id", 1), ("request_id", 0), ("client_id", 0),
                                   ("connection_epoch", 0), ("server_version", 1)))
            or (client_id is not None and evidence["client_id"] != client_id)
            or (connection_epoch is not None and evidence["connection_epoch"] != connection_epoch)
            or (con_id is not None and evidence["con_id"] != con_id)
            or (symbol is not None and evidence.get("symbol") != symbol)):
        return "ROSS_VOLUME_SCOPE_MISMATCH"
    if (quote_time_rejection(evidence.get("market_timestamp_utc"), "LAST_TRADE", now=now)
            or quote_time_rejection(evidence.get("received_at_utc"), "LAST_TRADE", now=now)):
        return "ROSS_VOLUME_STALE_OR_UNTIMED"
    raw = evidence.get("raw_value")
    if not _valid_raw_volume(raw):
        return "ROSS_VOLUME_VALUE_INVALID"
    return None


def _valid_raw_volume(value):
    # The official SDK uses a finite Decimal sentinel for an omitted size.
    # Reject it after exact integer conversion and after float rounding.
    numeric = type(value) is int or (type(value) is float and isfinite(value))
    return numeric and 0 <= value < _IBKR_UNSET_DECIMAL


def verified_volume_shares(evidence):
    """The supported source sends shares directly. Conversion is unnecessary."""
    if (isinstance(evidence, Mapping) and evidence.get("unit") == VERIFIED_SHARE_UNIT
            and evidence.get("unit_source") == SHARE_UNIT_SOURCE):
        raw, shares = evidence.get("raw_value"), evidence.get("shares")
        if _valid_raw_volume(raw) and type(shares) in (int, float) and shares == raw:
            return shares
    return None


def ross_adv20_volume_rejection(evidence, basis, *, now=None):
    """Validate the exact selected 35-day receipt behind Ross ADV20 authority."""
    if not isinstance(evidence, Mapping) or not evidence.get("calibration_id"):
        return "ROSS_VOLUME_CALIBRATION_UNAVAILABLE"
    if not isinstance(basis, Mapping) or basis.get("unit") != VERIFIED_SHARE_UNIT:
        return "ROSS_RVOL_ADV20_UNIT_UNVERIFIED"
    if (type(basis.get("average")) is not int
            or not _valid_raw_volume(basis["average"])
            or not basis["average"]
            or type(basis.get("total_shares")) is not int
            or not _valid_raw_volume(basis["total_shares"])
            or not basis["total_shares"]
            or type(basis.get("sample_count")) is not int
            or basis["sample_count"] != 20
            or basis["average"] != basis["total_shares"] // basis["sample_count"]):
        return "ROSS_RVOL_ADV20_VALUE_UNAVAILABLE"
    selected_dates = basis.get("selected_dates")
    try:
        selected_days = tuple(date.fromisoformat(value) for value in selected_dates)
        completed = basis.get("completed_at_utc")
        if isinstance(completed, str):
            completed = datetime.fromisoformat(completed.replace("Z", "+00:00"))
        current_received = evidence.get("received_at_utc")
        if isinstance(current_received, str):
            current_received = datetime.fromisoformat(current_received.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return "ROSS_RVOL_ADV20_DATES_MISMATCH"
    completed_ny_date = (
        completed.astimezone(ZoneInfo("America/New_York")).date()
        if isinstance(completed, datetime) and completed.utcoffset() is not None else None
    )
    current_ny_date = (
        current_received.astimezone(ZoneInfo("America/New_York")).date()
        if isinstance(current_received, datetime) and current_received.utcoffset() is not None else None
    )
    assessed_at = now or datetime.now(timezone.utc)
    if (not isinstance(assessed_at, datetime) or assessed_at.utcoffset() is None
            or type(selected_dates) is not tuple
            or len(selected_days) != 20
            or len(set(selected_days)) != 20
            or selected_days != tuple(sorted(selected_days))
            or completed_ny_date is None
            or completed > assessed_at
            or current_ny_date != completed_ny_date
            or any(day >= completed_ny_date or day < completed_ny_date - timedelta(days=35)
                   for day in selected_days)):
        return "ROSS_RVOL_ADV20_DATES_MISMATCH"
    identity = basis.get("contract_identity")
    identity_fields = (
        "symbol", "sec_type", "exchange", "currency", "primary_exchange",
        "trading_class", "local_symbol",
    )
    if (not isinstance(identity, Mapping)
            or any(not isinstance(evidence.get(field), str) or not evidence[field].strip()
                   for field in ("symbol", "security_type", "exchange", "currency",
                                 "primary_exchange", "trading_class", "local_symbol"))
            or any(not isinstance(identity.get(field), str) or not identity[field].strip()
                   for field in identity_fields)
            or type(identity.get("con_id")) is not int or identity["con_id"] <= 0
            or identity.get("symbol") != evidence.get("symbol")
            or identity.get("con_id") != evidence.get("con_id")
            or identity.get("sec_type") != evidence.get("security_type")
            or identity.get("exchange") != evidence.get("exchange")
            or identity.get("currency") != evidence.get("currency")
            or identity.get("primary_exchange") != evidence.get("primary_exchange")
            or identity.get("trading_class") != evidence.get("trading_class")
            or identity.get("local_symbol") != evidence.get("local_symbol")):
        return "ROSS_RVOL_ADV20_IDENTITY_MISMATCH"
    if (
        basis.get("basis") != "IBKR_RTH_TRADES_DAILY"
        or basis.get("end_received") is not True
        or type(basis.get("request_id")) is not int
        or basis["request_id"] < 0
        or basis["request_id"] == evidence.get("request_id")
        or basis.get("request_duration") != "35 D"
        or basis.get("request_end") != ""
        or basis.get("request_bar_size") != "1 day"
        or basis.get("request_what_to_show") != "TRADES"
        or basis.get("request_use_rth") != 1
        or basis.get("request_format_date") != 1
        or basis.get("request_keep_up_to_date") is not False
        or basis.get("request_chart_options_empty") is not True
        or basis.get("sdk_distribution") != evidence.get("sdk_distribution")
        or basis.get("calibration_id") != evidence["calibration_id"]
        or any(
            type(basis.get(field)) is not int
            or type(evidence.get(field)) is not int
            or basis[field] != evidence[field]
            for field in (
                "con_id",
                "client_id",
                "connection_epoch",
                "server_version",
            )
        )
    ):
        return "ROSS_RVOL_ADV20_BASIS_MISMATCH"
    return None


def ross_selected_adv20_rejection(evidence, basis, *, average, window, now=None):
    """Bind the selected scanner denominator to its own historical receipt."""
    reason = ross_adv20_volume_rejection(evidence, basis, now=now)
    if reason:
        return reason
    if type(average) not in (int, float) or basis["average"] != average:
        return "ROSS_RVOL_ADV20_VALUE_MISMATCH"
    if type(window) is not int or window != basis["sample_count"]:
        return "ROSS_RVOL_ADV20_WINDOW_MISMATCH"
    return None


def ross_entry_volume_rejection(intent, mode, *, client_id=None, connection_epoch=None, con_id=None):
    if str(getattr(mode, "value", mode)).upper() != "PAPER":
        return None
    read = intent.get if isinstance(intent, Mapping) else lambda key, default=None: getattr(intent, key, default)
    if str(read("strategy_name", "")).lower() not in {
        "rossmomentumstrategyv1", "ross_momentum", "rossmomentumstrategy",
    }:
        return None
    evidence = read("volume_evidence")
    source_rejection = native_stock_volume_rejection(
        evidence, client_id=client_id, connection_epoch=connection_epoch, con_id=con_id,
        symbol=str(read("symbol", "")).upper(),
    )
    if source_rejection:
        return source_rejection
    shares = verified_volume_shares(evidence)
    if shares is None:
        return "ROSS_VOLUME_UNIT_UNVERIFIED"
    from src.market_data.session_pct_change import normalize_session_label
    from src.strategies.ross_momentum.strategy_policy import RossMomentumPolicy, stock_selection_policy_for_session_phase

    session = normalize_session_label(str(evidence.get("scanner_session") or ""))
    # Scanner/strategy handoff can carry the finer operational clock phases
    # instead of the market-data session labels. Both clocks classify these as RTH.
    if session in {"RTH_OPEN", "RTH_MID", "RTH_LATE", "OPENING_0_30", "MORNING"}:
        stock_policy = stock_selection_policy_for_session_phase(RossMomentumPolicy(), session)
        if shares < stock_policy.min_volume:
            return "ROSS_VOLUME_BELOW_STOCK_SELECTION_MINIMUM"
    elif session not in {"PRE", "PREMARKET", "AH"}:
        return "ROSS_VOLUME_SESSION_UNSUPPORTED"
    if evidence.get("calibration_id") or os.environ.get("ROSS_PAPER_RELEASE_ENABLED") == "1":
        rvol_rejection = ross_adv20_volume_rejection(evidence, evidence.get("adv20_volume_basis"))
        if rvol_rejection:
            return rvol_rejection
    if evidence.get("scanner_execution_eligible") is not True:
        return "ROSS_VOLUME_SCANNER_EXECUTION_INELIGIBLE"
    return None
