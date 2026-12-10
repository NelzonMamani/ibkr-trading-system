from src.strategies.ross_momentum.strategy import _resolve_ross_pattern_cadence


def test_ross_registry_strategy_cadence_phase_mapping() -> None:
    # The registry adapter's cadence is separate from V1's PatternInputPolicy.
    assert _resolve_ross_pattern_cadence("RTH_OPEN") == ("1m", "10s", True)
    assert _resolve_ross_pattern_cadence("RTH_MID") == ("1m", "10s", True)
    assert _resolve_ross_pattern_cadence("RTH_LATE") == ("5m", "1m", True)
