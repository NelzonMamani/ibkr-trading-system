from __future__ import annotations

import importlib
import json
import sys

import pytest


def test_diagnostics_modules_import() -> None:
    assert importlib.import_module("src.cli.ibkr_scanner_diagnostics") is not None
    assert importlib.import_module("src.cli.test_trade_pipeline") is not None
    assert importlib.import_module("src.cli.live_readiness_check") is not None


def test_scanner_cli_arg_parsing() -> None:
    module = importlib.import_module("src.cli.ibkr_scanner_diagnostics")
    args = module.parse_args(["--dry-run"])
    assert args.dry_run is True


def test_trade_pipeline_cli_arg_parsing() -> None:
    module = importlib.import_module("src.cli.test_trade_pipeline")
    args = module.parse_args(["--symbol", "AAPL", "--execute-live", "--dry-run"])
    assert args.symbol == "AAPL"
    assert args.execute_live is True
    assert args.dry_run is True


def test_live_readiness_cli_arg_parsing() -> None:
    module = importlib.import_module("src.cli.live_readiness_check")
    args = module.parse_args(["--symbol", "AAPL", "--dry-run"])
    assert args.symbol == "AAPL"
    assert args.dry_run is True


def test_cli_entrypoints_run_without_crash() -> None:
    scanner = importlib.import_module("src.cli.ibkr_scanner_diagnostics")
    pipeline = importlib.import_module("src.cli.test_trade_pipeline")
    readiness = importlib.import_module("src.cli.live_readiness_check")

    assert scanner.main(["--dry-run"]) == 0
    assert pipeline.main(["--symbol", "AAPL", "--dry-run"]) == 0
    assert readiness.main(["--dry-run"]) == 0


def test_legacy_ross_execution_proof_refuses_live_before_symbol_selection(monkeypatch, tmp_path, capsys):
    proof = importlib.import_module("verification_scripts.ross_live_execution_proof_pipeline")
    out = tmp_path / "reports"

    def unexpected_selection(_args):
        pytest.fail("Unsupported LIVE mode must stop before symbol selection")

    monkeypatch.setenv("ENABLE_TEST_PIPELINE", "true")
    monkeypatch.setenv("TEST_PIPELINE_MODE", "LIVE")
    monkeypatch.setattr(sys, "argv", ["ross_live_execution_proof_pipeline.py", "--from-watchlist"])
    monkeypatch.setattr(proof, "OUT_DIR", out)
    monkeypatch.setattr(proof, "_choose_symbol", unexpected_selection)

    assert proof.main() == 2
    assert "TEST_PIPELINE_MODE must be DRY_RUN" in capsys.readouterr().out
    assert not out.exists()


def test_legacy_ross_execution_proof_dry_run_skips_broker_checks(monkeypatch, tmp_path):
    proof = importlib.import_module("verification_scripts.ross_live_execution_proof_pipeline")
    out = tmp_path / "reports"
    monkeypatch.setenv("ENABLE_TEST_PIPELINE", "true")
    monkeypatch.setenv("TEST_PIPELINE_MODE", "DRY_RUN")
    monkeypatch.setattr(sys, "argv", ["ross_live_execution_proof_pipeline.py", "--symbol", "AAPL"])
    monkeypatch.setattr(proof, "OUT_DIR", out)

    assert proof.main() == 0
    path, = out.glob("*.json")
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["pass"] and report["mode"] == "DRY_RUN"
    steps = {step["step"]: step["status"] for step in report["steps"]}
    assert steps["broker_ack"] == steps["fill_capture"] == "SKIP"


@pytest.mark.parametrize("sdk,release_blocker", [
    ("10.50.2", "OFFICIAL_SDK_LIVE_ORDERS_PAPER_ONLY"),
    ("9.81.1.post1", "LIVE_ORDER_WRITABILITY_NOT_EXERCISED"),
    (None, "IBKR_SDK_PROFILE_UNVERIFIED"),
])
@pytest.mark.parametrize("dry_run", [False, True])
def test_live_readiness_reports_diagnostics_separately_from_write_proof(
        monkeypatch, capsys, sdk, release_blocker, dry_run) -> None:
    from src.cli import live_readiness_check as readiness

    def sdk_profile():
        if sdk is None:
            raise RuntimeError("IBKR_SDK_PROFILE_UNVERIFIED")
        return sdk

    def scanner(*, dry_run):
        return {
            "broker": {"connection": "DRY_RUN" if dry_run else "ACTIVE"},
            "scanner": {"scanner_operational": True, "returned_symbols": 1},
        }

    def pipeline(*, symbol, dry_run, execute_live, dangerous_submit_live_order):
        assert execute_live is dangerous_submit_live_order is False
        return {
            "hydration": "SUCCESS",
            "pattern": {"detected_patterns": ["ABCD"]},
            "strategy": {"strategies_evaluated": ["ross_momentum"]},
            "risk": {"first_decision_result": "ALLOW"},
            "execution": {"order_would_be_placed": True},
        }

    monkeypatch.setattr(readiness, "require_supported_sdk", sdk_profile, raising=False)
    monkeypatch.setattr(readiness, "run_diagnostics", scanner)
    monkeypatch.setattr(readiness, "run_pipeline", pipeline)

    assert readiness.main(["--dry-run"] if dry_run else []) == (0 if dry_run else 1)
    output = capsys.readouterr().out
    assert "diagnostics_operational=True" in output
    assert "live_order_writability_verified=False" in output
    assert "overall_ready=False" in output
    assert f"live_release_blocker={release_blocker}" in output


def test_live_readiness_reports_native_profile_refusal_without_unfinished_sweep(monkeypatch, capsys):
    from src.cli import live_readiness_check as readiness

    def denied_pipeline(**kwargs):
        raise RuntimeError("IBKR_OFFICIAL_SDK_PAPER_SCOPE_UNVERIFIED")

    monkeypatch.setattr(readiness, "require_supported_sdk", lambda: "10.50.2", raising=False)
    monkeypatch.setattr(readiness, "run_diagnostics", lambda **kwargs: {
        "broker": {"connection": "FAILED"},
        "scanner": {"scanner_operational": False, "returned_symbols": 0},
    })
    monkeypatch.setattr(readiness, "run_pipeline", denied_pipeline)

    assert readiness.main([]) == 1
    output = capsys.readouterr().out
    assert "diagnostics_operational=False" in output
    assert "overall_ready=False" in output
    assert "live_release_blocker=OFFICIAL_SDK_LIVE_ORDERS_PAPER_ONLY" in output
