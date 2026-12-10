import math

import pytest

from src.strategies.mean_reversion.regime_permissions import (
    BenchmarkOpeningStructure,
    classify_benchmark_opening_structure,
)


UP_BLOCKS = (
    {"open": 100, "high": 105, "low": 99, "close": 104, "volume": 0},
    {"open": 101, "high": 106, "low": 100, "close": 105, "volume": 120},
    {"open": 102, "high": 107, "low": 101, "close": 106, "volume": 130},
)
DOWN_BLOCKS = (
    {"open": 105, "high": 106, "low": 100, "close": 102, "volume": 100},
    {"open": 103, "high": 105, "low": 99, "close": 101, "volume": 0},
    {"open": 102, "high": 103, "low": 98, "close": 99, "volume": 130},
)


@pytest.mark.parametrize(("blocks", "expected"), [
    (UP_BLOCKS, BenchmarkOpeningStructure.UP),
    (DOWN_BLOCKS, BenchmarkOpeningStructure.DOWN),
    (tuple(reversed(UP_BLOCKS)), BenchmarkOpeningStructure.NEITHER),
    (tuple(reversed(DOWN_BLOCKS)), BenchmarkOpeningStructure.NEITHER),
    (({"open": 42, "high": 42, "low": 42, "close": 42, "volume": 0},) * 3, BenchmarkOpeningStructure.NEITHER),
])
def test_p03_classifies_each_index_on_its_own_completed_blocks(blocks, expected):
    assert classify_benchmark_opening_structure(blocks) is expected


@pytest.mark.parametrize(("field", "index", "value"), [
    ("high", 0, 106),
    ("low", 1, 99),
    ("close", 1, 104),
    ("open", 1, 105),
    ("open", 1, 106),
])
def test_p03_requires_all_three_bodies_and_strict_range_and_close_progression(field, index, value):
    blocks = list(UP_BLOCKS)
    blocks[index] = dict(blocks[index], **{field: value})
    assert classify_benchmark_opening_structure(blocks) is BenchmarkOpeningStructure.NEITHER


def test_p03_does_not_apply_a_tolerance_to_valid_directional_structure():
    price = 100.0
    bounds = [price]
    for _ in range(5):
        bounds.append(math.nextafter(bounds[-1], math.inf))
    blocks = [
        {"open": lo, "high": hi, "low": lo, "close": hi, "volume": 0}
        for lo, hi in zip(bounds[::2], bounds[1::2], strict=True)
    ]
    assert classify_benchmark_opening_structure(blocks) is BenchmarkOpeningStructure.UP


@pytest.mark.parametrize(("field", "value"), [
    ("open", math.nan),
    ("high", math.inf),
    ("high", 103),
    ("low", 101),
    ("close", 0),
    ("close", True),
    ("close", "104"),
    ("volume", -1),
    ("volume", False),
])
def test_p03_invalid_completed_block_cannot_establish_neutral_structure(field, value):
    first = dict(UP_BLOCKS[0], **{field: value})
    assert classify_benchmark_opening_structure((first, *UP_BLOCKS[1:])) is BenchmarkOpeningStructure.UNKNOWN


@pytest.mark.parametrize("blocks", [
    (),
    UP_BLOCKS[:2],
    (*UP_BLOCKS, UP_BLOCKS[0]),
    ({}, *UP_BLOCKS[1:]),
    (None, *UP_BLOCKS[1:]),
])
def test_p03_does_not_infer_structure_from_missing_or_extra_blocks(blocks):
    assert classify_benchmark_opening_structure(blocks) is BenchmarkOpeningStructure.UNKNOWN
