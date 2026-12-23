from datetime import datetime, timezone

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.observation_management import compare_exits, _pressure

STOCK = CandidateIdentity("XYZ", con_id=42, currency="USD")
NOW = 1797864000


def clock(s):
    return datetime.fromtimestamp(NOW+s, timezone.utc)


def quote(s, bid):
    t = clock(s).isoformat()
    return clock(s), bid, bid+1, dict(
        symbol="XYZ", con_id=42, request_id=s+1, frozen_utc=t, bid_received_utc=t,
        ask_received_utc=t, last_trade_epoch=NOW+s)


def events():
    return [(clock(6), NOW, 7, (1, 2, 1, 2), 100),
            (clock(11), NOW+5, 7, (1, 2, 1, 2), 150),
            (clock(16), NOW+10, 7, (2, 2, 1, 1), 300)]


def test_pressure_is_causal_and_expires():
    signal = _pressure(events())
    assert signal(clock(0), clock(16)) is None
    assert signal(clock(0), clock(17))["red_green_ratio"] == 2
    assert signal(clock(1), clock(17)) is None
    assert signal(clock(0), clock(20)) is None


def test_conflicting_duplicate_and_changed_stream():
    rows = events()
    assert not _pressure(rows[1:])(clock(0), clock(17))
    assert _pressure(rows + rows[-1:])(clock(0), clock(17))
    conflict = (*rows[-1][:-1], 500)
    assert not _pressure(rows + [conflict])(clock(0), clock(17))
    rows[0] = (clock(6), NOW, 8, (1, 2, 1, 2), 100)
    assert not _pressure(rows)(clock(0), clock(17))


def test_protection_priority_and_no_retroactive_fill():
    for bid, reason in [(985, "SAMPLED_STOP"), (1001, "RED_VOLUME_5S")]:
        path = [quote(0, 999), quote(16, 1002), quote(17, bid), quote(18, 1025), quote(19, 1002)]
        result = compare_exits(STOCK, path, pressure=_pressure(events()))
        assert result["state"] == "GAPPED"
        for name in ("PRESSURE_2R", "PRESSURE_TRAIL"):
            row = result["outcomes"][name]
            assert row["exit_reason"] == reason
            assert row["bid_cents"] == bid
            assert row["execution_allowed"] is False


def test_pressure_trail_retains_ratchet():
    path = [quote(0, 999), quote(12, 1015), quote(17, 1002)]
    rows = compare_exits(STOCK, path, pressure=_pressure(events()))["outcomes"]
    assert rows["PRESSURE_TRAIL"]["exit_reason"] == "TRAILING_STOP"
    assert rows["PRESSURE_2R"]["exit_reason"] == "RED_VOLUME_5S"
