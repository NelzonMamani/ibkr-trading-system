from dataclasses import replace

import pytest

from src.strategies.range_bound_fade.edges import EDGE_METHODS, detect_edge
from test_p10_boundary_methods import Bar, _PATH, _mirror


def edge_rows(method, side):
    interior = Bar(101.6, 102.2, 101.2, 101.7)
    lower = Bar(101.7, 102, 100, 101.5)
    upper = Bar(101.5, 110, 101, 102.7)
    formation = [lower, interior, upper, interior, lower, interior, upper, interior, interior]
    last = Bar(101.4, 103.4, 101.2, 103)
    if method in {"BREAKDOWN_BODY_RECOVERY_VOLUME", "ALTERNATING_RAIL_ROTATION", "DISLOCATION_TO_PREPROBE_VWAP"}:
        episode = [Bar(100.65, 101.1, 99.3, 99.6, 90), Bar(99.9, 101.2, 99.7, 101., 125)]
        if method == "ALTERNATING_RAIL_ROTATION":
            formation[2] = formation[6] = Bar(101.6, 110., 101.5, 109.2)
    elif method == "CLIMACTIC_EDGE_REVERSAL":
        episode = [Bar(104.7, 104.9, 103.4, 103.6), Bar(103.7, 103.9, 102, 102.2),
                   Bar(100.6, 101.9, 99.3, 101.5, 220), last]
    elif method == "HIGH_EFFORT_STALLED_EDGE":
        episode = [Bar(100.7, 101, 100.2, 100.6),
                   Bar(100.4, 100.9, 100.1, 100.65, 220), last]
    else:
        episode = _PATH[method][-EDGE_METHODS[method]:]
    rows = formation + episode
    if side == "SHORT":
        return list(map(_mirror, rows)), [(90., 100.)] * len(rows)
    return rows, [(100., 110.)] * len(rows)


@pytest.mark.parametrize("method", sorted(EDGE_METHODS))
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_edge_targets_midpoint_and_requires_confirmed_remaining_room(method, side):
    rows, rails = edge_rows(method, side)
    trigger, stop, target = detect_edge(method, side, rows, rails)
    if method != "DISLOCATION_TO_PREPROBE_VWAP":
        assert target == sum(rails[-1]) / 2
    if side == "LONG":
        assert stop < trigger < target
        spent = replace(rows[-1], high=target)
    else:
        assert stop > trigger > target
        spent = replace(rows[-1], low=target)
    assert detect_edge(method, side, [*rows[:-1], spent], rails) is None
    assert detect_edge(method, side, rows, [*rails[:-1], (100., 113.)]) is None


@pytest.mark.parametrize("method", ["CLIMACTIC_EDGE_REVERSAL", "HIGH_EFFORT_STALLED_EDGE"])
def test_effort_must_actually_be_exceptional(method):
    rows, rails = edge_rows(method, "LONG")
    rows[-2] = replace(rows[-2], volume=100)
    assert detect_edge(method, "LONG", rows, rails) is None


def test_climax_needs_inbound_move_before_wide_rejection():
    rows, rails = edge_rows("CLIMACTIC_EDGE_REVERSAL", "LONG")
    rows[-4], rows[-3] = rows[-3], rows[-4]
    assert detect_edge("CLIMACTIC_EDGE_REVERSAL", "LONG", rows, rails) is None


def test_stalling_needs_small_range_at_same_shelf():
    rows, rails = edge_rows("HIGH_EFFORT_STALLED_EDGE", "LONG")
    rows[-2] = replace(rows[-2], high=101.8)
    assert detect_edge("HIGH_EFFORT_STALLED_EDGE", "LONG", rows, rails) is None


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("method", sorted(EDGE_METHODS))
def test_governed_entry_requires_observed_sweep_or_observed_indicator_cross(side, method):
    from src.strategies.range_bound_fade.edges import edge_trigger

    bars, rails = edge_rows(method, side)
    trigger = edge_trigger(method, side, bars, rails)
    if method in {"WICK_SWEEP_RECLAIM", "FAILED_CLOSE_REENTRY", "LOW_VOLUME_SWEEP_RETEST",
                  "CLIMACTIC_EDGE_REVERSAL", "BREAKDOWN_BODY_RECOVERY_VOLUME", "ALTERNATING_RAIL_ROTATION",
                  "DISLOCATION_TO_PREPROBE_VWAP"}:
        assert trigger == "XL_LIQUIDITY_SWEEP_RECLAIM"
    else:
        assert trigger in {"XL_EMA_RECLAIM", "XL_VWAP_RECLAIM"}


def test_pure_touch_cannot_masquerade_as_sweep_without_governed_cross():
    from src.strategies.range_bound_fade.edges import edge_trigger

    bars, rails = edge_rows("BOUNDARY_REJECTION", "LONG")
    bars[:-2] = [Bar(100.2, 100.5, 100.1, 100.2) for _ in bars[:-2]]
    assert detect_edge("BOUNDARY_REJECTION", "LONG", bars, rails)
    assert edge_trigger("BOUNDARY_REJECTION", "LONG", bars, rails) is None


def test_climax_activity_baseline_excludes_older_non_range_session():
    bars, rails = edge_rows("CLIMACTIC_EDGE_REVERSAL", "LONG")
    old = [Bar(104, 109, 101, 105, 10_000)] * 14
    combined = old + bars
    aligned = [rails[0]] * len(combined)
    assert detect_edge("CLIMACTIC_EDGE_REVERSAL", "LONG", combined, aligned) is None
    assert detect_edge("CLIMACTIC_EDGE_REVERSAL", "LONG", combined, aligned, formation_length=9)


def test_legacy_reactions_need_their_own_evidence():
    method = "BREAKDOWN_BODY_RECOVERY_VOLUME"
    bars, rails = edge_rows(method, "LONG")
    assert detect_edge(method, "LONG", [*bars[:-1], replace(bars[-1], volume=80)], rails) is None
    assert detect_edge("ALTERNATING_RAIL_ROTATION", "LONG", bars, rails) is None
    # Shrink the approach-to-VWAP gap below the specified one percent.
    quiet = [Bar(100, 100.2, 99.9, 100.1)] * 9
    assert detect_edge("DISLOCATION_TO_PREPROBE_VWAP", "LONG", quiet + bars[-2:], rails) is None
