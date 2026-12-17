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
    ("skip", None),
    ("match", None),
])
def test_native_calibration_diagnosis(native, monkeypatch, case, reason):
    monkeypatch.delenv("ROSS_TWS_VOLUME_COMPARATOR_PATH", raising=False)
    monkeypatch.delenv("ROSS_READ_ONLY_VOLUME_DIRECTORY", raising=False)
    monkeypatch.delenv("ROSS_READ_ONLY_VOLUME_SHA256", raising=False)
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
    if case == "skip":
        assert "unit_unverified_reason" not in evidence
        assert verified_volume_shares(evidence) is None
        assert "calibration_id" not in evidence
    elif reason:
        assert evidence["unit_unverified_reason"] == "ROSS_VOLUME_" + reason
        assert verified_volume_shares(evidence) is None
        assert "calibration_id" not in evidence
    else:
        assert "unit_unverified_reason" not in evidence
        assert verified_volume_shares(evidence) == 123456


def test_component_witnesses_are_contract_bound_and_revoked_together(native, monkeypatch):
    monkeypatch.delenv("ROSS_TWS_VOLUME_COMPARATOR_PATH", raising=False)
    monkeypatch.delenv("ROSS_READ_ONLY_VOLUME_DIRECTORY", raising=False)
    monkeypatch.delenv("ROSS_READ_ONLY_VOLUME_SHA256", raising=False)
    monkeypatch.delenv("ROSS_PAPER_RELEASE_ENABLED", raising=False)
    monkeypatch.setattr(native, "isConnected", lambda: True)
    native.serverVersion_ = 221

    def snapshot(symbol, con_id, exchange="NASDAQ"):
        target = contract()
        target.symbol, target.conId, target.primaryExchange = symbol, con_id, exchange
        ticker = native.reqMktData(target, snapshot=True)
        native.marketDataType(ticker.reqId, 1)
        native.tickString(ticker.reqId, 45, str(datetime.now(timezone.utc).timestamp()))
        native.tickSize(ticker.reqId, 8, Decimal(150000 + con_id))
        return native.snapshot_volume_evidence(ticker)

    def verify(sample, shares):
        return native.verify_us_stock_share_volume(
            sample, reference_shares=shares, observed_at=datetime.now(timezone.utc),
            con_id=sample["con_id"], send_us_stock_market_data_in_lots=False)

    for symbol, cid in (("AAA", 101), ("BBB", 102)):
        sample = snapshot(symbol, cid)
        assert verified_volume_shares(sample) is None
        assert verify(sample, 150000 + cid)
    assert verified_volume_shares(snapshot("CCC", 101)) is None
    assert verified_volume_shares(snapshot("AAA", 101, "NYSE")) is None
    for symbol, cid in (("AAA", 101), ("BBB", 102)):
        sample = snapshot(symbol, cid)
        assert verified_volume_shares(sample) == 150000 + cid
        assert native.ross_volume_source_current(sample)
        assert "calibration_id" not in sample

    monkeypatch.setenv("ROSS_PAPER_RELEASE_ENABLED", "1")
    assert verified_volume_shares(snapshot("AAA", 101)) is None
    monkeypatch.delenv("ROSS_PAPER_RELEASE_ENABLED")
    assert not verify(snapshot("BBB", 102), 1)
    assert verified_volume_shares(snapshot("BBB", 102)) is None
    assert verified_volume_shares(snapshot("AAA", 101)) is None
    assert verify(snapshot("AAA", 101), 150101)
    native._invalidate_position_queries()
    assert verified_volume_shares(snapshot("AAA", 101)) is None



def test_batch_refusal_reason_survives_snapshot_diagnostics(native, monkeypatch):
    monkeypatch.delenv("ROSS_TWS_VOLUME_COMPARATOR_PATH", raising=False)
    monkeypatch.setenv("ROSS_READ_ONLY_VOLUME_DIRECTORY", "private-batch")
    monkeypatch.setenv("ROSS_READ_ONLY_VOLUME_SHA256", "fixture")
    native.serverVersion_ = 221
    target = contract()
    target.primaryExchange = "NASDAQ"
    ticker = native.reqMktData(target, snapshot=True)
    native.marketDataType(ticker.reqId, 1)
    native.tickString(ticker.reqId, 45, str(datetime.now(timezone.utc).timestamp()))
    native.tickSize(ticker.reqId, 8, Decimal("123456"))

    def refuse(_):
        native._volume_calibration_refusal_reason = "ROSS_VOLUME_BATCH_MODE_UNAVAILABLE"
        return None

    monkeypatch.setattr(native, "_contract_volume_calibration", refuse)
    evidence = native.snapshot_volume_evidence(ticker)
    assert evidence["unit_unverified_reason"] == "ROSS_VOLUME_BATCH_MODE_UNAVAILABLE"
    assert verified_volume_shares(evidence) is None
