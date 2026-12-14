"""No caller-supplied detection can replace the missing Ross halt tape."""
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from src.strategies.ross_momentum.decision_policy import build_trade_intents, validate_entry_contract
from src.strategies.ross_momentum.patterns.pattern_types import Direction, PatternFamily, PatternResult


@pytest.mark.parametrize("changes", [
    {"setup_family_id": "HALT_RESUME", "setup_id": "P_HALT_RESUME", "pattern_name": "Halt Resume"},
    {"setup_family_id": "HALT_RESUME"},
    {"setup_id": "P_HALT_RESUME"},
    {"setup_family_id": "SF_HALT_RESUME"},
    {"pattern_name": "Halt Resume"},
    {"pattern_name": "Halt  Resume"},
    {"trigger_type": "HALT_RESUME"},
    {"trigger_type": "K_HALT_RESUME_STABILITY_CONFIRM"},
    {"setup_semantic": "HALT_RESUME_CONTINUATION"},
    {"setup_metadata": {"canonical_setup_id": "HALT_RESUME"}},
    {"setup_metadata": {"requested_setup_ids": ["HOD_BREAK", "HALT_RESUME"]}},
])
def test_claimed_halt_cannot_create_ross_intent(monkeypatch, changes):
    monkeypatch.setenv("RUN_MODE_EFFECTIVE", "PAPER")
    control = PatternResult("P_HOD_BREAK", "HOD_BREAK", PatternFamily.BREAKOUT,
                            True, Direction.LONG, .9, [], setup_family_id="HOD_BREAK",
                            trigger_level=10., stop_level=9., invalidation_level=9.,
                            target_suggestion="Prior resistance", rationale_text="Synthetic breakout")

    def intents(row):
        summary = SimpleNamespace(all_results=[row], conflict_flag=False, veto_flags=[])
        return build_trade_intents("ross_momentum", "TEST", summary,
                                   trigger_ready_now=True, session="RTH_OPEN")

    assert len(intents(control)) == 1
    claimed = replace(control, **changes)
    assert not intents(claimed)
    assert validate_entry_contract(asdict(claimed)) == (False, "disabled_no_halt_tape_in_pattern_inputs")
