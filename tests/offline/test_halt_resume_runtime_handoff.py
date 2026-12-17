"""Synthetic HALT_RESUME acquisition-to-runtime handoff; no broker or order authority."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from ibapi.client import EClient
from ibapi.contract import Contract

from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.patterns import pattern_trace
from src.strategies.ross_momentum.patterns.pattern_registry import RossPatternRegistry
from src.strategies.ross_momentum.patterns.pattern_trace import (
    build_runtime_pattern_inputs,
)
from src.strategies.ross_momentum.patterns.pattern_types import Direction


pytestmark = pytest.mark.real_historical_pacing


def _contract() -> Contract:
    selected = Contract()
    selected.symbol = "TEST"
    selected.secType = "STK"
    selected.exchange = "SMART"
    selected.primaryExchange = "NASDAQ"
    selected.currency = "USD"
    selected.localSymbol = "TEST"
    selected.tradingClass = "TEST"
    selected.conId = 42
    return selected


def _trade(at: datetime, *, price: str = "10.00", size: str = "100",
           past_limit: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        time=int(at.timestamp()),
        price=Decimal(price),
        size=Decimal(size),
        tickAttribLast=SimpleNamespace(
            pastLimit=past_limit,
            unreported=False,
        ),
        exchange="NASDAQ",
        specialConditions="",
    )


def _quote(at: datetime) -> SimpleNamespace:
    return SimpleNamespace(
        time=int(at.timestamp()),
        priceBid=Decimal("9.99"),
        priceAsk=Decimal("10.01"),
        sizeBid=Decimal("80"),
        sizeAsk=Decimal("90"),
        tickAttribBidAsk=SimpleNamespace(
            bidPastLow=False,
            askPastHigh=False,
        ),
    )


def _candles(now: datetime, *, seconds: int) -> list[Candle]:
    first = now - timedelta(seconds=seconds * 29)
    return [
        Candle(
            open=10.00 + index * 0.01,
            high=10.05 + index * 0.01,
            low=9.95 + index * 0.01,
            close=10.02 + index * 0.01,
            volume=10_000 + index,
            timestamp=first + timedelta(seconds=seconds * index),
        )
        for index in range(30)
    ]


def _runtime_row() -> dict[str, object]:
    # Deliberately omit con_id. Runtime reference ownership remains independent
    # of the fully qualified identity supplied with the HALT_RESUME receipt.
    return {
        "symbol": "TEST",
        "session_label": "RTH_MID",
        "last_price": 10.80,
        "bid": 10.79,
        "ask": 10.81,
        "spread": 0.02,
        "volume": 120_000,
        "pct_change": 8.5,
        "rvol": 6.0,
        "float_millions": 8.0,
        "prior_close": 9.9,
    }


def _future_receipt(receipt, observed_at: datetime):
    cutoff = observed_at.replace(microsecond=0) + timedelta(minutes=1)
    complete = cutoff + timedelta(seconds=1)
    return type(receipt)(
        trades=replace(
            receipt.trades,
            end_at_utc=cutoff,
            completed_at_utc=complete,
        ),
        bid_ask=replace(
            receipt.bid_ask,
            end_at_utc=cutoff,
            completed_at_utc=complete,
        ),
    )


def test_typed_acquisition_receipt_reaches_runtime_diagnostic_without_authority(
    monkeypatch,
) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("network/order path must not be used")

    monkeypatch.setattr(EClient, "connect", forbidden)
    monkeypatch.setattr(EClient, "placeOrder", forbidden)
    monkeypatch.setattr(EClient, "reqHistoricalTicks", forbidden)
    monkeypatch.setattr(EClient, "cancelHistoricalData", lambda *_args: None)

    client = IbkrClient("127.0.0.1", 7497, 17, 0.02, "DELAYED", True)
    client.snapshot_timeout_seconds = 2.0
    monkeypatch.setattr(client, "isConnected", lambda: True)
    monkeypatch.setattr(
        client,
        "_qualify_halt_resume_contract",
        lambda contract, identity: deepcopy(contract)
        if CandidateIdentity.from_contract(contract) == identity else None,
    )

    selected = _contract()
    # Selection owns this complete identity before acquisition. Runtime must not
    # infer it from the receipt.
    selected_identity = CandidateIdentity.from_contract(selected)
    cutoff = (
        datetime.now(timezone.utc).replace(second=0, microsecond=0)
        - timedelta(minutes=1)
    )
    window_start = cutoff - timedelta(minutes=2)
    sent: list[tuple[int, str]] = []

    def synthetic_historical_ticks(
        self,
        request_id,
        _contract_value,
        _start,
        _end,
        _number_of_ticks,
        family,
        _use_rth,
        _ignore_size,
        _options,
    ):
        sent.append((request_id, family))
        if family == "TRADES":
            rows = [
                _trade(window_start - timedelta(seconds=40)),
                _trade(
                    window_start - timedelta(seconds=30),
                    price="0",
                    size="0",
                    past_limit=True,
                ),
                _trade(window_start, price="0", size="0"),
            ]
            rows.extend(
                _trade(window_start + timedelta(seconds=seconds))
                for seconds in range(0, 120, 10)
            )
            rows.append(_trade(cutoff))
            self.historicalTicksLast(request_id, rows, True)
        else:
            rows = [
                _quote(window_start + timedelta(seconds=seconds))
                for seconds in range(1, 120, 10)
            ]
            rows.append(_quote(cutoff))
            self.historicalTicksBidAsk(request_id, rows, True)

    monkeypatch.setattr(EClient, "reqHistoricalTicks", synthetic_historical_ticks)
    receipt = client.acquire_halt_resume_evidence(
        selected,
        end_at_utc=cutoff,
        number_of_ticks=1000,
        use_rth=False,
    )

    assert sent == [(1, "TRADES"), (2, "BID_ASK")]
    assert receipt.contract_identity == selected_identity
    assert receipt.contract_identity is not selected_identity

    # Acquisition is complete. Any transport call from the runtime boundary is
    # a regression: the boundary may only accept the typed result.
    monkeypatch.setattr(EClient, "reqHistoricalTicks", forbidden)
    now = datetime.now(timezone.utc)
    by_timeframe = {
        "10s": _candles(now, seconds=10),
        "1m": _candles(now, seconds=60),
        "5m": _candles(now, seconds=300),
    }
    monkeypatch.setattr(
        pattern_trace,
        "get_intraday_bars",
        lambda **kwargs: by_timeframe[str(kwargs["timeframe"])],
    )

    absent, _ = build_runtime_pattern_inputs(
        symbol="TEST",
        row=_runtime_row(),
        snapshot=None,
        session_label="RTH_MID",
        session_phase="RTH_MID",
    )
    assert absent is not None
    assert absent.halt_resume_receipt is None
    assert absent.candidate_identity is None
    assert absent.halt_resume_diagnostics.status == "ABSENT"

    with pytest.raises(ValueError, match="requires receipt and selected identity"):
        build_runtime_pattern_inputs(
            symbol="TEST",
            row=_runtime_row(),
            snapshot=None,
            session_label="RTH_MID",
            session_phase="RTH_MID",
            halt_resume_receipt=receipt,
        )
    with pytest.raises(ValueError, match="requires receipt and selected identity"):
        build_runtime_pattern_inputs(
            symbol="TEST",
            row=_runtime_row(),
            snapshot=None,
            session_label="RTH_MID",
            session_phase="RTH_MID",
            halt_resume_candidate_identity=selected_identity,
        )
    with pytest.raises(ValueError, match="invalid halt/resume evidence receipt"):
        build_runtime_pattern_inputs(
            symbol="TEST",
            row=_runtime_row(),
            snapshot=None,
            session_label="RTH_MID",
            session_phase="RTH_MID",
            halt_resume_receipt={"receipt": True},
            halt_resume_candidate_identity=selected_identity,
        )
    with pytest.raises(ValueError, match="invalid halt/resume candidate identity"):
        build_runtime_pattern_inputs(
            symbol="TEST",
            row=_runtime_row(),
            snapshot=None,
            session_label="RTH_MID",
            session_phase="RTH_MID",
            halt_resume_receipt=receipt,
            halt_resume_candidate_identity={"con_id": 42},
        )
    for mismatch in (
        replace(selected_identity, con_id=43),
        replace(selected_identity, primary_exchange="NYSE"),
    ):
        with pytest.raises(ValueError, match="identity is not qualified"):
            build_runtime_pattern_inputs(
                symbol="TEST",
                row=_runtime_row(),
                snapshot=None,
                session_label="RTH_MID",
                session_phase="RTH_MID",
                halt_resume_receipt=receipt,
                halt_resume_candidate_identity=mismatch,
            )
    with pytest.raises(ValueError, match="conflicts with pattern symbol"):
        build_runtime_pattern_inputs(
            symbol="OTHER",
            row=_runtime_row(),
            snapshot=None,
            session_label="RTH_MID",
            session_phase="RTH_MID",
            halt_resume_receipt=receipt,
            halt_resume_candidate_identity=selected_identity,
        )
    with pytest.raises(ValueError, match="exceeds builder observation time"):
        build_runtime_pattern_inputs(
            symbol="TEST",
            row=_runtime_row(),
            snapshot=None,
            session_label="RTH_MID",
            session_phase="RTH_MID",
            halt_resume_receipt=_future_receipt(receipt, now),
            halt_resume_candidate_identity=selected_identity,
        )

    inputs, _ = build_runtime_pattern_inputs(
        symbol="TEST",
        row=_runtime_row(),
        snapshot=None,
        session_label="RTH_MID",
        session_phase="RTH_MID",
        halt_resume_receipt=receipt,
        halt_resume_candidate_identity=selected_identity,
    )

    assert inputs is not None
    assert inputs.halt_resume_receipt is receipt
    assert inputs.candidate_identity is selected_identity
    assert inputs.halt_resume_measurement is not None
    assert inputs.halt_resume_diagnostics.status == "MEASURED"
    assert inputs.halt_resume_diagnostics.complete is True
    assert inputs.halt_resume_diagnostics.bucket_count == 12
    assert inputs.halt_resume_diagnostics.minute_count == 2

    halt = next(
        result
        for result in RossPatternRegistry().run(inputs)
        if result.setup_id == "P_HALT_RESUME"
    )
    assert halt.detected is False
    assert halt.direction is Direction.NEUTRAL
    assert halt.rejection_reason == "disabled_no_halt_tape_in_pattern_inputs"
    assert halt.setup_metadata["halt_resume_evidence"]["status"] == "MEASURED"
    assert halt.trigger_type is None
    assert halt.trigger_level is None
    assert halt.stop_level is None
    assert halt.invalidation_level is None
    assert halt.entry_zone is None
    assert halt.stop_suggestion is None
    assert halt.target_suggestion is None
    for forbidden_field in ("target_level", "quantity", "order", "intent"):
        assert not hasattr(halt, forbidden_field)
        assert forbidden_field not in halt.setup_metadata
