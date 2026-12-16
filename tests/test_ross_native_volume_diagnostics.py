"""Diagnostic reasons never confer unit authority."""
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from src.domain.volume_evidence import verified_volume_shares
from test_post_pr1090_market_data_authority import contract, native


@pytest.mark.parametrize("case,reason", [
    ("missing", "COMPARATOR_MISSING"),
    ("invalidated", "CALIBRATION_INVALIDATED"),
    ("rejected", "COMPARATOR_REJECTED"),
    ("other", "CALIBRATION_CONTRACT_MISMATCH"),
    ("source", "DATA_NOT_LIVE"),
    ("scope", "SCOPE_MISMATCH"),
    ("skip", "CALIBRATION_NOT_ATTEMPTED"),
    ("match", None),
])
def test_native_calibration_diagnosis(native, monkeypatch, case, reason):
    monkeypatch.delenv("ROSS_TWS_VOLUME_COMPARATOR_PATH", raising=False)
    native.serverVersion_ = 221
    target = contract()
    target.primaryExchange = "NASDAQ"
    ticker = native.reqMktData(target, snapshot=True)
    native.marketDataType(ticker.reqId, 3 if case == "source" else 1)
    native.tickString(ticker.reqId, 45, str(datetime.now(timezone.utc).timestamp()))
    native.tickSize(ticker.reqId, 8, Decimal("123456"))
    if case == "scope":
        ticker.volumeClientId += 1
    if case == "invalidated":
        native._volume_calibration_invalidated = True
    if case == "rejected":
        monkeypatch.setenv("ROSS_TWS_VOLUME_COMPARATOR_PATH", "private-path")
    calibration = dict(con_id=target.conId, symbol=target.symbol, primary_exchange="NASDAQ",
                       calibration_id="fixture")
    if case == "other":
        calibration["symbol"] = "OTHER"
    monkeypatch.setattr(native, "_paper_volume_calibration",
                        lambda: calibration if case in ("match", "other") else None)
    evidence = native.snapshot_volume_evidence(ticker, retain_for_calibration=case != "skip")
    if reason:
        assert evidence["unit_unverified_reason"] == "ROSS_VOLUME_" + reason
        assert verified_volume_shares(evidence) is None
        assert "calibration_id" not in evidence
    else:
        assert "unit_unverified_reason" not in evidence
        assert verified_volume_shares(evidence) == 123456
