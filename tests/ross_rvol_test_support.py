"""Synthetic contract-bound Ross RVOL receipts for offline tests only."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


def strict_rvol_receipts(
    *,
    symbol: str,
    con_id: int,
    shares: int,
    average: int,
    request_id: int,
    observed_at: datetime,
    primary_exchange: str = "NASDAQ",
    trading_class: str | None = None,
    exchange: str = "SMART",
    currency: str = "USD",
    local_symbol: str | None = None,
    total_shares: int | None = None,
    client_id: int = 71,
    connection_epoch: int = 3,
    server_version: int = 226,
    sdk_distribution: str = "9.81.1.post1",
):
    """Return coherent current-volume and 35-day/20-session receipts.

    These values are synthetic test evidence, never natural READ_ONLY or PAPER
    observations. Weekends are skipped so the selected set resembles completed
    exchange sessions without pretending to model the exchange calendar.
    """
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("observed_at must be timezone-aware")
    normalized_symbol = str(symbol).upper()
    local_symbol = local_symbol or normalized_symbol
    trading_class = trading_class or normalized_symbol
    selected = []
    day = observed_at.astimezone(ZoneInfo("America/New_York")).date() - timedelta(days=1)
    while len(selected) < 20:
        if day.weekday() < 5:
            selected.append(day.isoformat())
        day -= timedelta(days=1)
    selected_dates = tuple(reversed(selected))
    calibration_id = f"synthetic-{normalized_symbol.lower()}-shares"
    identity = dict(
        symbol=normalized_symbol,
        con_id=con_id,
        sec_type="STK",
        exchange=exchange,
        primary_exchange=primary_exchange,
        trading_class=trading_class,
        currency=currency,
        local_symbol=local_symbol,
    )
    stamp = observed_at.astimezone(timezone.utc).isoformat()
    evidence = dict(
        raw_value=shares,
        shares=shares,
        source="IBKR_NATIVE_TICK_SIZE",
        tick_type=8,
        session_basis="IBKR_CURRENT_TRADING_DAY_CUMULATIVE",
        symbol=normalized_symbol,
        con_id=con_id,
        security_type="STK",
        exchange=exchange,
        currency=currency,
        primary_exchange=primary_exchange,
        trading_class=trading_class,
        local_symbol=local_symbol,
        request_id=request_id,
        client_id=client_id,
        connection_epoch=connection_epoch,
        server_version=server_version,
        sdk_distribution=sdk_distribution,
        received_at_utc=stamp,
        market_timestamp_utc=stamp,
        market_data_status="LIVE",
        mixed_volume_tick_types=False,
        nonlive_type_observed=False,
        broker_error_observed=False,
        unit="SHARES",
        unit_source="TWS_WATCHLIST_SHARE_COMPARISON",
        calibration_id=calibration_id,
    )
    exact_total = average * 20 if total_shares is None else total_shares
    basis = dict(
        basis="IBKR_RTH_TRADES_DAILY",
        contract_identity=identity,
        con_id=con_id,
        client_id=client_id,
        connection_epoch=connection_epoch,
        server_version=server_version,
        sdk_distribution=sdk_distribution,
        request_id=request_id + 1000,
        request_duration="35 D",
        request_end="",
        request_bar_size="1 day",
        request_what_to_show="TRADES",
        request_use_rth=1,
        request_format_date=1,
        request_keep_up_to_date=False,
        request_chart_options_empty=True,
        completed_at_utc=stamp,
        end_received=True,
        unit="SHARES",
        calibration_id=calibration_id,
        average=exact_total // 20,
        total_shares=exact_total,
        sample_count=20,
        selected_dates=selected_dates,
    )
    return evidence, basis
