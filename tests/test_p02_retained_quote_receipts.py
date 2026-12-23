from datetime import datetime, timezone

import pytest

from src.config.runtime_config import RunMode
from src.domain.market_snapshot import MarketSnapshot
from src.strategy.strategy_runner import StrategyRunner
from test_strategy_runner_strategy_isolation import configure, config, eligible_candidate


NOW = datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc)
START = "2026-11-13T16:29:59+00:00"
AFTER = "2026-11-13T16:30:00.000001+00:00"


def run(rows, snapshots):
    configure("statistical_intraday_momentum")
    return StrategyRunner().process(
        strategy_key="statistical_intraday_momentum", watchlist=rows, snapshots=snapshots,
        session_label="RTH", timestamp_utc=NOW.isoformat(), mode=RunMode.SIM, session_phase="RTH_MID",
    )


@pytest.mark.parametrize("changes", [
    {"snapshot_asof_utc": AFTER},
    {"snapshot_asof_utc": START},
    {"snapshot_asof_utc": None},
    {"snapshot_receipts": {"request_started_at_utc": AFTER}},
    {"snapshot_receipts": {"request_completed_at_utc": START}},
    {"snapshot_receipts": {"field.last": AFTER}},
    {"snapshot_receipts": True},
])
@pytest.mark.parametrize("with_native_snapshot", [False, True])
def test_registered_runner_refuses_contradictory_retained_receipts(changes, with_native_snapshot, capsys):
    valid = {
        "timestamp_utc": NOW.isoformat(), "timestamp_source": "LAST_TRADE", "rejection_flags": [],
        "snapshot_asof_utc": NOW.isoformat(),
        "snapshot_receipts": {"request_started_at_utc": START, "field.last": NOW.isoformat()},
    }
    rows = [eligible_candidate(symbol="BAD", quote_evidence={**valid, **changes}),
            eligible_candidate(symbol="GOOD", quote_evidence=valid),
            eligible_candidate(symbol="LEGACY")]
    snapshots = ({"BAD": MarketSnapshot(symbol="BAD", last=100., bid=99.99, ask=100.01, asof_utc=NOW,
                   market_timestamp_utc=NOW, timestamp_source="LAST_TRADE")}
                 if with_native_snapshot else {})
    assert [intent.symbol for intent in run(rows, snapshots)] == ["GOOD", "LEGACY"]
    assert "QUOTE_EVIDENCE_BLOCKED:MD_SNAPSHOT_" in capsys.readouterr().out


@pytest.mark.parametrize("snapshot", [True, {}, []])
def test_registered_runner_skips_non_snapshot_then_evaluates_next_row(snapshot, capsys):
    rows = [eligible_candidate(symbol="BAD"), eligible_candidate(symbol="GOOD")]
    assert [intent.symbol for intent in run(rows, {"BAD": snapshot})] == ["GOOD"]
    assert "INVALID_SNAPSHOT" in capsys.readouterr().out


@pytest.mark.parametrize("second", ["DUP", "dup", " DUP "])
@pytest.mark.parametrize("conflict", [True, False])
def test_registered_runner_skips_ambiguous_symbol_without_losing_peer(second, conflict, capsys):
    first = eligible_candidate(symbol="DUP", con_id=101)
    other = eligible_candidate(symbol=second, con_id=202 if conflict else 101)
    peer = eligible_candidate(symbol="GOOD", con_id=303)
    for rows in ([first, peer, other], [other, peer, first]):
        assert [intent.symbol for intent in run(rows, {})] == ["GOOD"]
        assert "DUPLICATE_WATCHLIST_SYMBOL" in capsys.readouterr().out
    assert [intent.symbol for intent in run([first], {})] == ["DUP"]


@pytest.mark.parametrize("with_snapshot", [(), ("AAA",), ("AAA", "BBB")])
def test_registered_runner_rejects_multiple_symbols_claiming_one_contract(with_snapshot, capsys):
    from types import SimpleNamespace

    first = eligible_candidate(symbol="AAA", con_id=101)
    second = SimpleNamespace(**eligible_candidate(symbol="BBB", con_id=101, spread=.02))
    peer = eligible_candidate(symbol="GOOD", con_id=303)
    snapshots = {
        symbol: MarketSnapshot(symbol=symbol, con_id=101, last=100., bid=99.99, ask=100.01, asof_utc=NOW)
        for symbol in with_snapshot
    }
    for rows in ([first, peer, second], [second, peer, first]):
        assert [intent.symbol for intent in run(rows, snapshots)] == ["GOOD"]
        assert capsys.readouterr().out.count("DUPLICATE_WATCHLIST_CONTRACT") == 2
    assert [intent.symbol for intent in run([first], snapshots)] == ["AAA"]


@pytest.mark.parametrize("bad_id", [True, 1.0, "1", [], {}])
def test_invalid_contract_claim_cannot_shadow_valid_peer(bad_id, capsys):
    rows = [eligible_candidate(symbol="BAD", con_id=bad_id),
            eligible_candidate(symbol="GOOD", con_id=1),
            eligible_candidate(symbol="NOID"), eligible_candidate(symbol="LEGACY", con_id=None)]
    assert [intent.symbol for intent in run(rows, {})] == ["GOOD", "NOID", "LEGACY"]
    assert "UNVERIFIED_QUOTE_SECURITY" in capsys.readouterr().out
