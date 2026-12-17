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
    history = dict(common, basis=HISTORICAL_BASIS, request_id=10000 + cid,
                   end_received=True, completed_at_utc=stamp, bars=[["20261215", 8000 + cid]])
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
    assert {(receipt["client_id"], receipt["connection_epoch"]) for receipt in result.values()} == {(5, 1)}
    paths = [directory / f"{cid}.json" for cid in result]
    assert load_volume_calibration_batch(paths, now=NOW) == result
    with pytest.raises(FileExistsError):
        prepare_volume_calibration_batch(inputs, directory, now=NOW)
    with pytest.raises(RuntimeError, match="DUPLICATE_CONTRACT"):
        load_volume_calibration_batch(paths * 2, now=NOW)
    with pytest.raises(RuntimeError, match="TRADING_DATE_CHANGED"):
        load_volume_calibration_batch(paths, now=NOW + timedelta(days=1))


@pytest.mark.parametrize(("leg", "value", "gate"), [
    ("watchlist", -1, "WATCHLIST_REQUEST_ID"),
    ("watchlist", False, "WATCHLIST_REQUEST_ID"),
    ("watchlist", 1.5, "WATCHLIST_REQUEST_ID"),
    ("history", -1, "HISTORICAL_REQUEST_ID"),
    ("history", False, "HISTORICAL_REQUEST_ID"),
    ("history", 1.5, "HISTORICAL_REQUEST_ID"),
])
def test_request_ids_are_nonnegative_integers(tmp_path, leg, value, gate):
    probe, comparison = pair(tmp_path, 101)
    record = json.loads(probe.read_text())
    record[leg]["request_id"] = value
    probe.write_text(json.dumps(record))
    directory = tmp_path / "output"
    with pytest.raises(RuntimeError, match=gate):
        prepare_volume_calibration_batch([(probe, comparison)], directory, now=NOW)
    assert not directory.exists()


@pytest.mark.parametrize(("source_leg", "target_leg"), [
    ("watchlist", "watchlist"),
    ("watchlist", "history"),
])
def test_write_rejects_global_request_id_collisions(
        tmp_path, source_leg, target_leg):
    first = pair(tmp_path, 101)
    second = pair(tmp_path, 102)
    first_probe = json.loads(first[0].read_text())
    second_probe = json.loads(second[0].read_text())
    second_probe[target_leg]["request_id"] = first_probe[source_leg]["request_id"]
    second[0].write_text(json.dumps(second_probe))
    directory = tmp_path / "output"
    with pytest.raises(RuntimeError, match="BATCH_REQUEST_ID_CONFLICT"):
        prepare_volume_calibration_batch([first, second], directory, now=NOW)
    assert not directory.exists()


def test_runtime_load_revalidates_cross_leg_request_id_uniqueness(tmp_path):
    from src.ibkr.volume_calibration import batch_digest, read_only_batch

    root = tmp_path / "batch"
    receipts = prepare_volume_calibration_batch(
        [pair(tmp_path, 101), pair(tmp_path, 102)], root, now=NOW)
    digest = batch_digest(receipts)
    first = json.loads((root / "101.json").read_text())
    second_path = root / "102.json"
    second = json.loads(second_path.read_text())
    second["probe"]["history"]["request_id"] = first["probe"]["watchlist"]["request_id"]
    second_path.write_text(json.dumps(second))
    paths = sorted(root.iterdir())

    with pytest.raises(RuntimeError, match="BATCH_REQUEST_ID_CONFLICT"):
        load_volume_calibration_batch(paths, now=NOW)
    with pytest.raises(RuntimeError, match="BATCH_REQUEST_ID_CONFLICT"):
        read_only_batch(root, digest, now=NOW)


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


@pytest.mark.parametrize("mode,read_only,allowed,reason", [
    ("READ_ONLY", True, True, None),
    ("PAPER", True, False, "ROSS_VOLUME_BATCH_MODE_UNAVAILABLE"),
    ("LIVE", True, False, "ROSS_VOLUME_BATCH_MODE_UNAVAILABLE"),
    ("SIM", True, False, "ROSS_VOLUME_BATCH_MODE_UNAVAILABLE"),
    ("READ_ONLY", False, False, "ROSS_VOLUME_BATCH_MODE_UNAVAILABLE"),
])
def test_pinned_batch_on_one_readonly_connection(
        tmp_path, monkeypatch, mode, read_only, allowed, reason):
    from threading import Event
    from types import SimpleNamespace
    from src.config import runtime_config
    from src.adapters.brokers.ibkr import ibkr_client
    from src.ibkr.volume_calibration import batch_digest

    monkeypatch.delenv("ROSS_PAPER_RELEASE_ENABLED", raising=False)
    monkeypatch.delenv("ROSS_TWS_VOLUME_COMPARATOR_PATH", raising=False)
    monkeypatch.delenv("ROSS_TWS_VOLUME_CALIBRATION_SHA256", raising=False)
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
    if reason:
        assert client._volume_calibration_refusal_reason == reason
    assert client._contract_volume_calibration(103) is None
    if allowed:
        (root / "101.json").write_text("{}")
        # Every lookup revalidates the complete pinned directory. Mutating A
        # invalidates B even when B is requested first.
        assert client._contract_volume_calibration(102) is None
        assert client._contract_volume_calibration(101) is None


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



def test_batch_requires_one_connection_scope_before_writing(tmp_path):
    first = pair(tmp_path, 101)
    second = pair(tmp_path, 102)
    probe = json.loads(second[0].read_text())
    for source in probe.values():
        source["connection_epoch"] = 2
    second[0].write_text(json.dumps(probe))
    output = tmp_path / "output"
    with pytest.raises(RuntimeError, match="BATCH_SCOPE_MISMATCH"):
        prepare_volume_calibration_batch([first, second], output, now=NOW)
    assert not output.exists()


def test_batch_root_symlink_is_rejected(tmp_path):
    from src.ibkr.volume_calibration import batch_digest, read_only_batch

    root = tmp_path / "batch"
    receipts = prepare_volume_calibration_batch([pair(tmp_path, 101)], root, now=NOW)
    link = tmp_path / "batch-link"
    try:
        link.symlink_to(root, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable on this host")
    with pytest.raises(RuntimeError, match="BATCH_CONTENTS"):
        read_only_batch(link, batch_digest(receipts), now=NOW)


@pytest.mark.parametrize("case,reason", [
    ("partial", "ROSS_VOLUME_BATCH_CONFIGURATION_MISSING"),
    ("paper", "ROSS_VOLUME_BATCH_PAPER_RELEASE_CONFLICT"),
    ("comparator", "ROSS_VOLUME_BATCH_CONFIGURATION_CONFLICT"),
    ("disconnected", "ROSS_VOLUME_BATCH_SCOPE_UNAVAILABLE"),
])
def test_batch_refusal_reason_is_specific(tmp_path, monkeypatch, case, reason):
    from threading import Event
    from types import SimpleNamespace
    from src.config import runtime_config
    from src.adapters.brokers.ibkr import ibkr_client
    from src.ibkr.volume_calibration import batch_digest

    root = tmp_path / "batch"
    receipts = prepare_volume_calibration_batch([pair(tmp_path, 101)], root, now=NOW)
    monkeypatch.setenv("ROSS_READ_ONLY_VOLUME_DIRECTORY", str(root))
    monkeypatch.setenv("ROSS_READ_ONLY_VOLUME_SHA256", batch_digest(receipts))
    monkeypatch.setattr(runtime_config, "get_run_mode", lambda: runtime_config.RunMode.READ_ONLY)
    monkeypatch.setattr(ibkr_client, "datetime", SimpleNamespace(now=lambda tz: NOW))
    client = object.__new__(ibkr_client.IbkrClient)
    client._stop_event = Event()
    client.readonly_enabled = True
    client.isConnected = lambda: case != "disconnected"
    client.client_id = 5
    client._position_connection_epoch = 1
    client.serverVersion = lambda: 221
    client._quote_trace = SimpleNamespace(sdk_distribution=OFFICIAL_SDK_VERSION)
    if case == "partial":
        monkeypatch.delenv("ROSS_READ_ONLY_VOLUME_SHA256")
    elif case == "paper":
        monkeypatch.setenv("ROSS_PAPER_RELEASE_ENABLED", "1")
    elif case == "comparator":
        monkeypatch.setenv("ROSS_TWS_VOLUME_COMPARATOR_PATH", "private")

    assert client._contract_volume_calibration(101) is None
    assert client._volume_calibration_refusal_reason == reason
