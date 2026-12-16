"""GAP_GO completed source cadence; synthetic fixtures only."""

from dataclasses import asdict, replace
from datetime import timedelta

import pytest

from src.setup_engine.setup_families.ross_families import GapGoPattern
from src.strategies.ross_momentum.decision_policy import validate_entry_contract
from test_gap_go_structural_handoff import source


@pytest.mark.parametrize("missing_index", [1, 2])
def test_gap_go_rejects_missing_completed_source_interval(missing_index):
    inputs = source()
    candles = list(inputs.candles)
    del candles[missing_index]

    result = GapGoPattern().evaluate(replace(inputs, candles=candles))

    assert result.detected is False
    assert result.rejection_reason == "GAP_GO_GAPPED_CANDLE_STRUCTURE"


def test_gap_go_excludes_forming_tail_before_source_continuity_check():
    inputs = source()
    forming = replace(
        inputs.candles[-1],
        timestamp=inputs.observed_at_utc,
    )

    result = GapGoPattern().evaluate(
        replace(
            inputs,
            candles=[*inputs.candles, forming],
            observed_at_utc=inputs.observed_at_utc + timedelta(seconds=5),
        )
    )

    assert result.detected is True
    assert result.setup_metadata["source_bar_count"] == len(inputs.candles) + 1
    assert result.setup_metadata["completed_bar_count"] == len(inputs.candles)


def test_gap_go_continuity_validation_preserves_mapping_candles():
    inputs = source()
    candles = [asdict(candle) for candle in inputs.candles]

    rejection, retained = GapGoPattern.validated_candles(
        candles,
        clock=inputs.observed_at_utc,
        timeframe="1m",
        require_clock=True,
    )

    assert rejection is None
    assert retained == candles


def test_gap_go_intrabar_execution_validation_does_not_require_contiguous_history():
    inputs = source()
    candles = [inputs.candles[-2], inputs.candles[-1]]
    candles[-1] = replace(
        candles[-1],
        timestamp=candles[0].timestamp + timedelta(minutes=2),
    )

    rejection, retained = GapGoPattern.validated_candles(
        candles,
        clock=inputs.observed_at_utc + timedelta(minutes=1),
        timeframe="1m",
        require_clock=True,
        completed_only=False,
    )

    assert rejection is None
    assert retained == candles


def test_gap_go_contiguous_source_retains_structural_stop_entry_veto():
    result = GapGoPattern().evaluate(source())

    assert result.detected is True
    assert validate_entry_contract(result) == (
        False,
        "gap_go_structural_stop_authority_missing",
    )
