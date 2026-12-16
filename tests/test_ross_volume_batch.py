"""Offline batch validation with isolated, temporary test inputs."""
from datetime import datetime, timedelta, timezone
import json

import pytest

from src.ibkr.sdk_profile import OFFICIAL_SDK_VERSION
from src.ibkr.volume_calibration import (
    HISTORICAL_BASIS, load_volume_calibration_batch, prepare_volume_calibration_batch,
)

NOW = datetime(2026, 12, 16, 15, tzinfo=timezone.utc)


def pair(root, cid, **changes):
    stamp = NOW.isoformat()
    common = dict(con_id=cid, client_id=5, connection_epoch=1, server_version=221)
    watch = dict(common, symbol=f"TEST{cid}", source="IBKR_NATIVE_TICK_SIZE", request_id=cid,
                 sdk_distribution=OFFICIAL_SDK_VERSION, session_basis="IBKR_CURRENT_TRADING_DAY_CUMULATIVE",
                 security_type="STK", currency="USD", primary_exchange="NASDAQ", tick_type=8,
                 market_data_status="LIVE", raw_value=100000 + cid,
                 market_timestamp_utc=stamp, received_at_utc=stamp)
    history = dict(common, basis=HISTORICAL_BASIS, end_received=True, completed_at_utc=stamp,
                   bars=[["20261215", 8000 + cid]])
    display = dict(tws_build="10.37.1", con_id=cid, watchlist_observed_at=stamp,
                   watchlist_shares=100000 + cid, historical_bar_date="20261215",
                   historical_bar_shares=8000 + cid, watchlist_shares_setting=True,
                   historical_shares_setting=True)
    display.update(changes)
    probe, comparison = root / f"probe-{cid}", root / f"display-{cid}"
    probe.write_text(json.dumps(dict(watchlist=watch, history=history)))
    comparison.write_text(json.dumps(display))
    return probe, comparison


def test_independent_receipts_and_no_overwrite(tmp_path):
    directory = tmp_path / "output"
    inputs = [pair(tmp_path, cid) for cid in (101, 102)]
    result = prepare_volume_calibration_batch(inputs, directory, now=NOW)
    assert set(result) == {101, 102}
    assert result[101]["calibration_id"] != result[102]["calibration_id"]
    paths = [directory / f"{cid}.json" for cid in result]
    assert load_volume_calibration_batch(paths, now=NOW) == result
    with pytest.raises(FileExistsError):
        prepare_volume_calibration_batch(inputs, directory, now=NOW)
    with pytest.raises(RuntimeError, match="DUPLICATE_CONTRACT"):
        load_volume_calibration_batch(paths * 2, now=NOW)
    with pytest.raises(RuntimeError, match="TRADING_DATE_CHANGED"):
        load_volume_calibration_batch(paths, now=NOW + timedelta(days=1))


@pytest.mark.parametrize("issue", ["duplicate", "swapped", "history", "setting", "empty", "duplicate_key"])
def test_failed_batch_leaves_no_receipts(tmp_path, issue):
    first = pair(tmp_path, 101)
    second = pair(tmp_path, 102)
    pairs = [first, second]
    if issue == "duplicate":
        pairs[1] = first
    elif issue == "swapped":
        pairs[1] = (second[0], first[1])
    elif issue == "history":
        pairs[1] = pair(tmp_path, 102, historical_bar_shares=8101)
    elif issue == "setting":
        pairs[1] = pair(tmp_path, 102, watchlist_shares_setting=False)
    elif issue == "empty":
        pairs = []
    else:
        second[1].write_text('{"con_id": 102, ' + second[1].read_text()[1:])
    directory = tmp_path / "output"
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_VOLUME_"):
        prepare_volume_calibration_batch(pairs, directory, now=NOW)
    assert not directory.exists()


@pytest.mark.parametrize("mode,read_only,allowed", [
    ("READ_ONLY", True, True), ("PAPER", True, False), ("LIVE", True, False),
    ("SIM", True, False), ("READ_ONLY", False, False)])
def test_pinned_batch_on_one_readonly_connection(tmp_path, monkeypatch, mode, read_only, allowed):
    from threading import Event
    from types import SimpleNamespace
    from src.config import runtime_config
    from src.adapters.brokers.ibkr import ibkr_client
    from src.ibkr.volume_calibration import batch_digest

    root = tmp_path / "batch"
    receipts = prepare_volume_calibration_batch([pair(tmp_path, 101), pair(tmp_path, 102)], root, now=NOW)
    monkeypatch.setenv("ROSS_READ_ONLY_VOLUME_DIRECTORY", str(root))
    monkeypatch.setenv("ROSS_READ_ONLY_VOLUME_SHA256", batch_digest(receipts))
    monkeypatch.setattr(runtime_config, "get_run_mode", lambda: runtime_config.RunMode(mode))
    monkeypatch.setattr(ibkr_client, "datetime", SimpleNamespace(now=lambda tz: NOW))
    client = object.__new__(ibkr_client.IbkrClient)
    client._stop_event = Event()
    client.readonly_enabled = read_only
    client.isConnected = lambda: True
    client.client_id = 5
    client._position_connection_epoch = 1
    client.serverVersion = lambda: 221
    client._quote_trace = SimpleNamespace(sdk_distribution=OFFICIAL_SDK_VERSION)
    for cid in receipts:
        assert client._contract_volume_calibration(cid) == (receipts[cid] if allowed else None)
    assert client._contract_volume_calibration(103) is None
    if allowed:
        (root / "101.json").write_text("{}")
        assert client._contract_volume_calibration(101) is None
        assert client._contract_volume_calibration(102) is None


def test_directory_digest_and_filename_binding(tmp_path):
    from src.ibkr.volume_calibration import batch_digest, read_only_batch
    root = tmp_path / "batch"
    receipts = prepare_volume_calibration_batch([pair(tmp_path, 101)], root, now=NOW)
    with pytest.raises(RuntimeError, match="BATCH_DIGEST"):
        read_only_batch(root, "bad", now=NOW)
    (root / "101.json").rename(root / "102.json")
    with pytest.raises(RuntimeError, match="BATCH_FILENAME"):
        read_only_batch(root, batch_digest(receipts), now=NOW)


def test_private_batch_command_does_not_invoke_transport(tmp_path, monkeypatch, capsys):
    import sys
    from scripts.certification import quote_transport_diagnostic as cli
    from src.ibkr import volume_calibration as calibration

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(NOW.timestamp(), tz)

    root = tmp_path / "outputs"
    values = [str(p) for cid in (101, 102) for p in pair(tmp_path, cid)]
    monkeypatch.setattr(calibration, "datetime", Clock)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "argv", ["diagnostic", "prepare-volume-batch", str(root), *values])
    capsys.readouterr()
    assert cli.main() == 0
    line = capsys.readouterr().out.splitlines()[-1]
    assert line.startswith("READ_ONLY_VOLUME_BATCH_PREPARED 2 ")
    assert str(tmp_path) not in line
    assert set(calibration.read_only_batch(root, line.split()[-1])) == {101, 102}
    assert cli.main() == 2  # existing outputs never overwritten


def test_batch_size_limit_matches_read_only_loader(tmp_path):
    from src.ibkr.volume_calibration import batch_digest, read_only_batch

    inputs = [pair(tmp_path, cid) for cid in range(101, 152)]
    directory = tmp_path / "output"
    with pytest.raises(RuntimeError, match="BATCH_TOO_LARGE"):
        prepare_volume_calibration_batch(inputs, directory, now=NOW)
    assert not directory.exists()

    result = prepare_volume_calibration_batch(inputs[:50], directory, now=NOW)
    assert read_only_batch(directory, batch_digest(result), now=NOW) == result
    paths = list(directory.iterdir())
    with pytest.raises(RuntimeError, match="BATCH_TOO_LARGE"):
        load_volume_calibration_batch(paths + [tmp_path / "missing"], now=NOW)


def test_removing_batch_settings_cannot_restore_an_earlier_component_witness(tmp_path, monkeypatch):
    from threading import Event
    from types import SimpleNamespace
    from src.config import runtime_config
    from src.adapters.brokers.ibkr import ibkr_client
    from src.ibkr.volume_calibration import batch_digest

    monkeypatch.setattr(ibkr_client, "datetime", SimpleNamespace(now=lambda tz: NOW))
    monkeypatch.setattr(runtime_config, "get_run_mode", lambda: runtime_config.RunMode.READ_ONLY)
    client = object.__new__(ibkr_client.IbkrClient)
    client._stop_event = Event()
    client.readonly_enabled = True
    client.isConnected = lambda: True
    client.client_id = 5
    client._position_connection_epoch = 1
    client.serverVersion = lambda: 221
    client._quote_trace = SimpleNamespace(sdk_distribution=OFFICIAL_SDK_VERSION)
    client._request_id_conflicted = lambda rid: False
    sample = dict(con_id=102, symbol="ABC", primary_exchange="NASDAQ", request_id=9,
                  client_id=5, connection_epoch=1, server_version=221,
                  sdk_distribution=OFFICIAL_SDK_VERSION)
    client._volume_unit_witnesses = {102: (client._volume_witness_scope(sample, NOW), 8)}
    assert client._has_volume_witness(sample)

    root = tmp_path / "batch"
    receipts = prepare_volume_calibration_batch([pair(tmp_path, 101)], root, now=NOW)
    monkeypatch.setenv("ROSS_READ_ONLY_VOLUME_DIRECTORY", str(root))
    monkeypatch.setenv("ROSS_READ_ONLY_VOLUME_SHA256", batch_digest(receipts))
    assert client._contract_volume_calibration(101) == receipts[101]
    monkeypatch.delenv("ROSS_READ_ONLY_VOLUME_DIRECTORY")
    monkeypatch.delenv("ROSS_READ_ONLY_VOLUME_SHA256")
    assert client._contract_volume_calibration(102) is None
    assert not client._has_volume_witness(sample)
