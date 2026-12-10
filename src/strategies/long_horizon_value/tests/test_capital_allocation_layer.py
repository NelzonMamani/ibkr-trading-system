import pytest

from src.models.data_models import TradeIntent
from src.strategies.long_horizon_value.runner import LongHorizonValueRunner


def _intent(action: str = "BUY") -> TradeIntent:
    intent = TradeIntent(
        symbol="AAPL",
        direction="LONG",
        strategy_name="LongHorizonValue",
        confidence=0.7,
        rationale="test",
    )
    setattr(intent, "action", action)
    return intent


def test_default_tier_applied_when_missing() -> None:
    runner = LongHorizonValueRunner()
    intents, reports = runner._apply_capital_allocation_layer(intents=[_intent("BUY")], context={})

    assert getattr(intents[0], "conviction_tier") == "C"
    assert any(report.get("status") == "CAPITAL_ALLOCATION_SNAPSHOT" for report in reports)


def test_tier_weight_respected() -> None:
    runner = LongHorizonValueRunner()
    intents, _ = runner._apply_capital_allocation_layer(
        intents=[_intent("BUY")],
        context={"conviction_tier": "B"},
    )

    assert getattr(intents[0], "target_weight") == 0.05


def test_max_position_clamp_works() -> None:
    runner = LongHorizonValueRunner()
    intents, _ = runner._apply_capital_allocation_layer(
        intents=[_intent("BUY")],
        context={"conviction_tier": "A"},
    )

    assert getattr(intents[0], "target_weight") == 0.08


def test_first_entry_uses_half_target_weight() -> None:
    runner = LongHorizonValueRunner()
    intents, _ = runner._apply_capital_allocation_layer(
        intents=[_intent("BUY")],
        context={"conviction_tier": "B", "existing_position_weight": 0.0},
    )

    assert getattr(intents[0], "proposed_tranche_weight") == 0.025


def test_add_uses_remaining_portion_split_across_three_tranches() -> None:
    runner = LongHorizonValueRunner()
    intents, _ = runner._apply_capital_allocation_layer(
        intents=[_intent("ADD")],
        context={"conviction_tier": "A", "existing_position_weight": 0.02},
    )

    assert getattr(intents[0], "target_weight") == 0.08
    assert getattr(intents[0], "proposed_tranche_weight") == 0.02


def test_sell_and_trim_untouched() -> None:
    runner = LongHorizonValueRunner()
    sell_intent = _intent("SELL")
    trim_intent = _intent("TRIM")

    intents, reports = runner._apply_capital_allocation_layer(
        intents=[sell_intent, trim_intent],
        context={"conviction_tier": "A", "existing_position_weight": 0.01},
    )

    assert len(intents) == 2
    assert not hasattr(intents[0], "target_weight")
    assert not hasattr(intents[1], "target_weight")
    assert reports == []

@pytest.mark.parametrize(("existing_weight", "expected"), [(0, .03), (.07, .01), (.09, 0)])
def test_runner_preview_buy_respects_new_allocation_and_remaining_position(existing_weight, expected):
    result = LongHorizonValueRunner().run({
        "mode": "SIM", "watchlist": [{"symbol": "AAPL"}], "conviction_tier": "A",
        "existing_position_weight": {"AAPL": existing_weight},
    })

    assert result["trade_intents"] == []
    snapshot, = [report for report in result["reports"] if report["status"] == "CAPITAL_ALLOCATION_SNAPSHOT"]
    assert snapshot["target_weight"] == .08
    assert snapshot["proposed_tranche_weight"] == pytest.approx(expected, abs=1e-12)


@pytest.mark.parametrize("existing_weight", [True, -0.01, "unknown", None, float("nan"), float("inf"), 2])
def test_runner_preview_reports_invalid_existing_weight_without_sizing(existing_weight):
    result = LongHorizonValueRunner().run({
        "mode": "SIM", "watchlist": [{"symbol": "AAPL"}], "conviction_tier": "A",
        "existing_position_weight": {"AAPL": existing_weight},
    })

    assert result["trade_intents"] == []
    assert any(report["status"] == "INVALID_EXISTING_POSITION_WEIGHT" for report in result["reports"])
    assert all(report["status"] != "CAPITAL_ALLOCATION_SNAPSHOT" for report in result["reports"])


@pytest.mark.parametrize(("symbol", "weight_key"), [("AAPL", "aapl"), ("aapl", "AAPL")])
def test_runner_preview_applies_existing_weight_regardless_of_symbol_case(symbol, weight_key):
    result = LongHorizonValueRunner().run({
        "mode": "SIM", "watchlist": [{"symbol": symbol}], "conviction_tier": "A",
        "existing_position_weight": {weight_key: .07, "default": 0.0},
    })

    assert result["trade_intents"] == []
    snapshot, = [report for report in result["reports"] if report["status"] == "CAPITAL_ALLOCATION_SNAPSHOT"]
    assert snapshot["proposed_tranche_weight"] == pytest.approx(.01)


@pytest.mark.parametrize("alias", ["aapl", " aapl "])
def test_runner_preview_reports_ambiguous_existing_symbol_weight_without_sizing(alias):
    result = LongHorizonValueRunner().run({
        "mode": "SIM", "watchlist": [{"symbol": "AAPL"}], "conviction_tier": "A",
        "existing_position_weight": {"AAPL": .07, alias: 0.0},
    })

    assert result["trade_intents"] == []
    assert any(report["status"] == "INVALID_EXISTING_POSITION_WEIGHT" for report in result["reports"])
    assert all(report["status"] != "CAPITAL_ALLOCATION_SNAPSHOT" for report in result["reports"])


@pytest.mark.parametrize("tier", ["unknown", "", False, {"AAPL": None}, {"default": "D"}])
def test_runner_preview_reports_invalid_supplied_conviction_without_sizing(tier):
    result = LongHorizonValueRunner().run({
        "mode": "SIM", "watchlist": [{"symbol": "AAPL"}], "conviction_tier": tier,
    })

    assert result["trade_intents"] == []
    assert any(report["status"] == "INVALID_CONVICTION_TIER" for report in result["reports"])
    assert all(report["status"] != "CAPITAL_ALLOCATION_SNAPSHOT" for report in result["reports"])


@pytest.mark.parametrize(("symbol", "tier_key"), [("AAPL", "aapl"), ("aapl", "AAPL")])
def test_runner_preview_applies_conviction_tier_regardless_of_symbol_case(symbol, tier_key):
    result = LongHorizonValueRunner().run({
        "mode": "SIM", "watchlist": [{"symbol": symbol}],
        "conviction_tier": {tier_key: "C", "default": "A"},
    })

    assert result["trade_intents"] == []
    snapshot, = [report for report in result["reports"] if report["status"] == "CAPITAL_ALLOCATION_SNAPSHOT"]
    assert snapshot["conviction_tier"] == "C"
    assert snapshot["proposed_tranche_weight"] == pytest.approx(.015)


@pytest.mark.parametrize("alias", ["aapl", " aapl "])
def test_runner_preview_reports_ambiguous_symbol_conviction_without_sizing(alias):
    result = LongHorizonValueRunner().run({
        "mode": "SIM", "watchlist": [{"symbol": "AAPL"}],
        "conviction_tier": {"AAPL": "A", alias: "C"},
    })

    assert result["trade_intents"] == []
    assert any(report["status"] == "INVALID_CONVICTION_TIER" for report in result["reports"])
    assert all(report["status"] != "CAPITAL_ALLOCATION_SNAPSHOT" for report in result["reports"])
