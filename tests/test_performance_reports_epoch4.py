from __future__ import annotations

import json
from decimal import Inexact, Overflow, Underflow, localcontext
from pathlib import Path
import sys
from uuid import uuid4

import pytest

repo_root = Path(__file__).resolve().parents[1]
sys.path.append(str(repo_root))
sys.path.append(str(repo_root / "src"))

from performance.storage_reports import generate_reports_from_storage
from storage.serialization import canonical_json
from storage.sqlite_store import SCHEMA_VERSION, SQLiteStore, now_iso


def test_performance_reports_epoch4_from_storage(tmp_path):
    db_path = tmp_path / "reports.db"
    store = SQLiteStore(str(db_path))
    store.initialize_schema()

    run_id = str(uuid4())
    cycle_id = str(uuid4())
    now = now_iso()
    store.insert_run(
        {
            "run_id": run_id,
            "started_at": now,
            "started_at_utc": now,
            "ended_at": None,
            "ended_at_utc": None,
            "hostname": "host",
            "user": "tester",
            "app_version": "TEST",
            "git_sha": "deadbeef",
            "run_mode": "PAPER",
            "effective_run_mode": "PAPER",
            "event_replay_mode": "RUN",
            "resolved_config_json": canonical_json({"sample": True}),
            "config_fingerprint": "fingerprint",
            "schema_version": SCHEMA_VERSION,
            "system_version": "TEST",
            "created_at": now,
        }
    )
    store.insert_cycle(
        {
            "cycle_id": cycle_id,
            "run_id": run_id,
            "tick": 1,
            "session": "RTH",
            "market_session": "RTH",
            "cycle_started_at": now,
            "cycle_ended_at": now,
            "scanner_n": 0,
            "scanner_candidates_count": 0,
            "patterns_n": 0,
            "patterns_count": 0,
            "signals_count": 0,
            "intents_n": 0,
            "intents_count": 0,
            "risk_n": 0,
            "risk_decisions_count": 0,
            "exec_n": 0,
            "execution_results_count": 0,
            "closed_n": 2,
            "trade_outcomes_count": 2,
            "warnings_json": "[]",
            "created_at": now,
        }
    )
    store.insert_trade_outcomes(
        [
            {
                "trade_outcome_id": str(uuid4()),
                "run_id": run_id,
                "cycle_id": cycle_id,
                "symbol": "AAA",
                "trader_type": "MANUAL",
                "strategy_name": "TEST",
                "direction": "LONG",
                "entry_price": 10.0,
                "exit_price": 12.0,
                "quantity": 1,
                "gross_realised_pnl": 2.0,
                "commission": 0.1,
                "net_realised_pnl": 1.9,
                "duration_ticks": 5,
                "outcome": "WIN",
                "closed_at": now,
                "payload_json": canonical_json({"symbol": "AAA"}),
                "created_at": now,
            },
            {
                "trade_outcome_id": str(uuid4()),
                "run_id": run_id,
                "cycle_id": cycle_id,
                "symbol": "BBB",
                "trader_type": "MANUAL",
                "strategy_name": "TEST",
                "direction": "LONG",
                "entry_price": 20.0,
                "exit_price": 19.0,
                "quantity": 1,
                "gross_realised_pnl": -1.0,
                "commission": 0.1,
                "net_realised_pnl": -1.1,
                "duration_ticks": 5,
                "outcome": "LOSS",
                "closed_at": now,
                "payload_json": canonical_json({"symbol": "BBB"}),
                "created_at": now,
            },
        ]
    )

    snapshot_payload = {
        "total_trades": 2,
        "trade_outcomes": [
            {"exit_category": "EXIT_TARGET"},
            {"exit_category": "EXIT_STOP_LOSS"},
        ],
        "rule_adherence": {"stop_loss_violations": 0},
    }
    store.insert_performance_snapshot(
        {
            "performance_snapshot_id": str(uuid4()),
            "run_id": run_id,
            "cycle_id": cycle_id,
            "tick": 1,
            "payload_json": canonical_json(snapshot_payload),
            "created_at": now,
        }
    )

    artifacts = generate_reports_from_storage(
        store,
        run_id,
        "daily",
        output_dir=str(tmp_path / "reports"),
    )
    with open(artifacts.json_path, "r", encoding="utf-8") as handle:
        payload = json.load(handle)

    assert payload["summary"]["total_trades"] == 2
    assert payload["summary"]["wins"] == 1
    assert payload["summary"]["losses"] == 1
    assert payload["summary"]["gross_pnl"] == pytest.approx(1.0)
    assert payload["summary"]["total_commissions"] == pytest.approx(0.2)
    assert payload["summary"]["net_pnl"] == pytest.approx(0.8)
    assert payload["exit_category_distribution"]["EXIT_TARGET"] == 1
    assert payload["rule_adherence"]["stop_loss_violations"] == 0

    store.close()


@pytest.mark.parametrize(("gross", "fee", "net", "gross_count", "fee_count", "net_count"), [
    (2.0, None, 2.0, 2, 1, 2),
    (2.0, 0.1, None, 2, 2, 1),
    (float("inf"), "unavailable", float("inf"), 1, 1, 1),
])
def test_storage_report_distinguishes_missing_amounts_from_known_zero(
        tmp_path, gross, fee, net, gross_count, fee_count, net_count):
    first_day = "2026-12-01T15:00:00+00:00"
    next_day = "2026-12-02T15:00:00+00:00"
    store = SQLiteStore(str(tmp_path / "reports.db"))
    try:
        store.initialize_schema()
        store.insert_run({"run_id": "paper", "run_mode": "PAPER", "started_at_utc": first_day})
        store.insert_trade_outcomes([
            dict(trade_outcome_id="zero", run_id="paper", strategy_name="Known",
                 trader_type="MANUAL", closed_at=first_day, outcome="FLAT",
                 gross_realised_pnl=0, commission=0, net_realised_pnl=0),
            dict(trade_outcome_id="partial", run_id="paper", strategy_name="Incomplete",
                 trader_type="AUTOMATED", closed_at=next_day, outcome="WIN",
                 gross_realised_pnl=gross, commission=fee, net_realised_pnl=net),
        ])
        artifacts = generate_reports_from_storage(store, "paper", "daily", output_dir=str(tmp_path / "reports"))
    finally:
        store.close()

    payload = json.loads(Path(artifacts.json_path).read_text(encoding="utf-8"))
    summary = payload["summary"]
    assert summary["total_trades"] == 2
    assert summary["gross_pnl"] == (2.0 if gross_count == 2 else None)
    assert summary["total_commissions"] == (0.1 if fee_count == 2 else None)
    assert summary["net_pnl"] is summary["avg_pnl_per_trade"] is None
    assert payload["amount_basis"] == "stored_trade_outcome_fields"
    assert summary["amount_coverage"] == dict(gross=gross_count, commission=fee_count,
                                              net_recorded=net_count, net_with_commission=1)
    known = payload["by_strategy"]["Known"]
    assert known["gross_pnl"] == known["total_commissions"] == known["net_pnl"] == known["avg_pnl_per_trade"] == 0.0
    assert known["amount_coverage"] == dict(gross=1, commission=1, net_recorded=1, net_with_commission=1)
    incomplete = payload["by_strategy"]["Incomplete"]
    assert incomplete["net_pnl"] is None
    assert incomplete["amount_coverage"]["net_with_commission"] == 0
    assert payload["by_trader_type"]["AUTOMATED"] == incomplete
    assert payload["periods"]["2026-12-01"]["summary"] == known
    assert payload["periods"]["2026-12-02"]["summary"] == incomplete
    assert "net_pnl=UNKNOWN avg_pnl=UNKNOWN net_coverage=1/2" in Path(artifacts.text_path).read_text(encoding="utf-8")


def test_ross_fee_impact_from_stored_results(tmp_path):
    store = SQLiteStore(str(tmp_path / "fees.db"))
    try:
        store.initialize_schema()
        store.insert_run({"run_id": "paper", "run_mode": "PAPER",
                          "started_at_utc": "2026-12-15T14:30:00+00:00"})
        rows = [(.03, .05, -.02), (.04, .04, 0), (.10, .02, .08), (-.02, .02, -.04),
                (.01, None, .01), (.01, .05, .01)]
        store.insert_trade_outcomes([
            dict(trade_outcome_id=str(i), run_id="paper", strategy_name="ROSS" if i < 4 else str(i),
                 gross_realised_pnl=gross, commission=fee, net_realised_pnl=net,
                 closed_at="2026-12-15T14:31:00+00:00")
            for i, (gross, fee, net) in enumerate(rows)
        ])
        report = generate_reports_from_storage(store, "paper", "daily", output_dir=str(tmp_path))
    finally:
        store.close()
    data = json.loads(Path(report.json_path).read_text(encoding="utf-8"))
    metrics = data["by_strategy"]["ROSS"]["after_costs"]
    assert metrics["gross_winners_to_loss"] == metrics["gross_winners_to_flat"] == 1
    assert metrics["win_rate"] == .25
    assert metrics["average_winner"] == .08
    assert metrics["average_loser"] == pytest.approx(-.03)
    assert metrics["expectancy"] == pytest.approx(.005)
    for key in ("4", "5"):
        assert data["by_strategy"][key]["after_costs"] is None
    assert data["summary"]["after_costs"] is None
    assert data["periods"]["2026-12-15"]["summary"]["after_costs"] is None


@pytest.mark.parametrize("gross,fee,net,available", [
    (.03, .005, .02, True), (.03, .005, .03, True), (.03, 0, .03, True),
    (.03, .0051, .03, False), (None, .01, .02, False), (.03, None, .02, False),
    (.03, .01, None, False), (.03, float("nan"), .02, False),
])
def test_after_costs_cent_precision_and_coverage(gross, fee, net, available):
    from performance.storage_reports import _normalize_trade_outcomes, _summarize_trades
    rows = _normalize_trade_outcomes([dict(gross_realised_pnl=gross, commission=fee,
                                           net_realised_pnl=net)])
    metrics = _summarize_trades(rows)["after_costs"]
    assert (metrics is not None) == available
    if available:
        assert metrics["average_loser"] is None
        assert metrics["expectancy"] == net
    assert _summarize_trades([])["after_costs"] is None


@pytest.mark.parametrize("ambient_precision", [1, 2, 10, 28])
def test_after_costs_reconciliation_ignores_ambient_decimal_precision(
        ambient_precision):
    from performance.storage_reports import _normalize_trade_outcomes, _summarize_trades

    def metrics(net):
        rows = _normalize_trade_outcomes([dict(
            gross_realised_pnl=123456789.03,
            commission=.005,
            net_realised_pnl=net,
        )])
        return _summarize_trades(rows)["after_costs"]

    with localcontext() as context:
        context.prec = ambient_precision
        assert metrics(123456789.02) is not None
        assert metrics(123456789.04) is None


def test_after_costs_reconciliation_ignores_ambient_range_and_traps():
    from performance.storage_reports import _normalize_trade_outcomes, _summarize_trades

    def metrics(gross, net):
        rows = _normalize_trade_outcomes([dict(
            gross_realised_pnl=gross,
            commission=0,
            net_realised_pnl=net,
        )])
        return _summarize_trades(rows)["after_costs"]

    with localcontext() as context:
        context.prec = 2
        context.Emin = -9
        context.Emax = 9
        for signal in (Inexact, Overflow, Underflow):
            context.traps[signal] = True
        assert metrics(1e20, 1e20) is not None
        assert metrics(1e-20, 1e-20) is not None
