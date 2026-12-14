"""Contract conflicts cannot authorize a same-day Ross premarket high."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.ibkr.market_data_client import HistoricalDataResult
from src.market_data.candidate_identity import CandidateIdentity
from src.market_data.reference_resolver import PersistentReferenceCache
from src.strategies.common.candles.candle_types import Candle


@pytest.mark.parametrize("field,value", [
    ("currency", "EUR"), ("primary_exchange", "NYSE"),
    ("local_symbol", "OTHER"), ("trading_class", "ALT"), ("sec_type", "OPT"),
])
@pytest.mark.parametrize("stage", ["first", "restart"])
def test_premarket_high_cannot_cross_conflicting_contracts(tmp_path, field, value, stage):
    identity = CandidateIdentity("PRET", 123, currency="USD", primary_exchange="NASDAQ",
                                 local_symbol="PRET", trading_class="NMS")
    other = replace(identity, **{field: value})
    start = datetime(2026, 12, 14, 9, tzinfo=timezone.utc)
    now = start + timedelta(minutes=330)
    bars = tuple(Candle(10., 10.3, 9.9, 10.2, 100, timestamp=start+timedelta(minutes=i))
                 for i in range(330))
    history = HistoricalDataResult("COMPLETE_BARS", bars, True, contract_identity=identity)
    path = tmp_path / "pre.json"
    if stage == "first":
        record = PersistentReferenceCache(path).retain_premarket(
            identity, replace(history, contract_identity=other), observed_at=now)
    else:
        original = PersistentReferenceCache(path).retain_premarket(identity, history, observed_at=now)
        assert original["status"] == "COMPLETE_PRE"
        record = PersistentReferenceCache(path).retain_premarket(
            other, HistoricalDataResult("DISCONNECTED"), observed_at=now)
    assert record["status"] not in {"COMPLETE_PRE", "COMPLETE_TO_OBSERVATION"}
    assert "high" not in record
    if stage == "restart":
        assert PersistentReferenceCache(path).premarket_record(
            identity, observed_at=now)["high"] == 10.3


def test_disconnected_bootstrap_can_recover_from_real_completed_history(tmp_path):
    identity = CandidateIdentity("PRET", 123, currency="USD")
    now = datetime(2026, 12, 14, 9, 1, tzinfo=timezone.utc)
    cache = PersistentReferenceCache(tmp_path / "pre.json")
    missing = HistoricalDataResult("DISCONNECTED")
    assert cache.retain_premarket(identity, missing, observed_at=now)["status"] == "PARTIAL"
    candle = Candle(10., 10.3, 9.9, 10.2, 100, timestamp=now-timedelta(minutes=1))
    history = HistoricalDataResult("COMPLETE_BARS", (candle,), True, contract_identity=identity)
    assert cache.retain_premarket(identity, history, observed_at=now)["status"] == "COMPLETE_TO_OBSERVATION"


def test_reader_cannot_relabel_or_replace_same_contract_id(tmp_path):
    identity = CandidateIdentity("PRET", 123, currency="USD")
    now = datetime(2026, 12, 14, 9, 1, tzinfo=timezone.utc)
    cache = PersistentReferenceCache(tmp_path / "pre.json")
    candle = Candle(10., 10.3, 9.9, 10.2, 100, timestamp=now-timedelta(minutes=1))
    history = HistoricalDataResult("COMPLETE_BARS", (candle,), True, contract_identity=identity)
    original = cache.retain_premarket(identity, history, observed_at=now)
    other = replace(identity, symbol="OTHER")
    conflict = cache.retain_premarket(other, replace(history, contract_identity=other), observed_at=now)
    assert conflict["status"] == "CONFLICTED" and "high" not in conflict
    assert cache.premarket_record(identity, observed_at=now) == original
    cache.put(("premarket:"+identity.key,), dict(original, source_identity=None))
    assert cache.premarket_record(identity, observed_at=now)["status"] == "CONFLICTED"
