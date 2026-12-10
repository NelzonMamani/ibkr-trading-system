import pytest

from src.config.runtime_config import RunMode
from src.core.faults import (
    FaultCategory,
    FaultEvent,
    FaultSeverity,
    classify_exception,
    decide_recovery_action,
    RecoveryAction,
)


def test_classify_file_not_found_is_io():
    fault = classify_exception(FileNotFoundError("missing"))
    assert fault.category == FaultCategory.IO


def test_classify_key_error_is_data():
    fault = classify_exception(KeyError("symbol"))
    assert fault.category == FaultCategory.DATA


def test_classify_runtime_safety_flagged_as_safety():
    fault = classify_exception(RuntimeError("[SAFETY] tripwire"))
    assert fault.category == FaultCategory.SAFETY


def test_live_policy_enforces_halt_and_skip_rules():
    safety_fault = FaultEvent(
        category=FaultCategory.SAFETY,
        severity=FaultSeverity.CRITICAL,
        message="halt me",
        exception_type="RuntimeError",
    )
    unknown_fault = FaultEvent(
        category=FaultCategory.UNKNOWN,
        severity=FaultSeverity.CRITICAL,
        message="unknown",
        exception_type="Exception",
    )
    data_fault = FaultEvent(
        category=FaultCategory.DATA,
        severity=FaultSeverity.WARNING,
        message="data issue",
        exception_type="ValueError",
    )

    assert decide_recovery_action(safety_fault, RunMode.LIVE) == RecoveryAction.HALT_SYSTEM
    assert decide_recovery_action(unknown_fault, RunMode.LIVE) == RecoveryAction.HALT_SYSTEM
    assert decide_recovery_action(data_fault, RunMode.LIVE) == RecoveryAction.SKIP_STAGE


@pytest.mark.parametrize(
    ("run_mode", "exception", "recommended_action", "fallback_reason"),
    [
        (RunMode.PAPER, OSError("storage unavailable"), "RETRY", "FAULT_RETRY_NOT_IMPLEMENTED"),
        (RunMode.READ_ONLY, ValueError("bad market data"), "SKIP_STAGE", "FAULT_SKIP_STAGE_NOT_IMPLEMENTED"),
        (RunMode.LIVE, OSError("storage unavailable"), "ABORT_CYCLE", None),
    ],
)
def test_core_fault_event_reports_the_action_taken(
    monkeypatch, run_mode, exception, recommended_action, fallback_reason,
):
    from src.core.event_collector import EventCollector
    from src.core.orchestrator import CoreOrchestrator
    from src.core.stop_controller import StopController

    orchestrator = CoreOrchestrator.__new__(CoreOrchestrator)
    orchestrator.run_mode = run_mode
    orchestrator.event_collector = EventCollector()
    orchestrator.stop_controller = StopController()
    orchestrator._halted = False
    cycle_attempts = []
    trace = []

    def fail_cycle():
        cycle_attempts.append(True)
        raise exception

    def record_trace(stage, payload):
        trace.append((stage, payload["reason_code"]))

    monkeypatch.setattr(orchestrator, "_run_once_inner", fail_cycle)
    monkeypatch.setattr(orchestrator, "_trace_event", record_trace)

    assert orchestrator.run_once() is False
    assert cycle_attempts == [True]
    detected, taken = orchestrator.event_collector.snapshot_all()
    assert detected.event_type == "FAULT_DETECTED"
    assert taken.event_type == "FAULT_ACTION_TAKEN"
    assert taken.payload["recommended_action"] == recommended_action
    assert taken.payload["effective_action"] == "ABORT_CYCLE"
    assert taken.payload.get("fallback_reason") == fallback_reason
    assert trace == [("HALT", fallback_reason or "FAULT_ABORT_CYCLE")]


def test_legacy_fault_action_payload_still_validates():
    from src.core.faults import fault_to_payload
    from src.events.event_schema import validate_event

    fault = classify_exception(OSError("storage unavailable"))
    payload = fault_to_payload(fault, RunMode.PAPER, RecoveryAction.RETRY)

    validate_event("FAULT_ACTION_TAKEN", payload)
