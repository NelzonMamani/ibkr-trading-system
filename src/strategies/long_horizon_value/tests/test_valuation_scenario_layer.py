from types import SimpleNamespace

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


def test_equal_weighted_intrinsic_when_weights_missing() -> None:
    runner = LongHorizonValueRunner()
    intents, reports = runner._apply_valuation_scenario_layer(
        watchlist=[{"symbol": "AAPL"}],
        intents=[_intent("BUY")],
        context={
            "price_by_symbol": {"AAPL": 100.0},
            "intrinsic_value_by_symbol": {"AAPL": {"base": 130.0, "bear": 90.0, "bull": 170.0}},
        },
    )

    assert getattr(intents[0], "valuation_weighted_intrinsic") == 130.0
    assert any(r.get("status") == "VALUATION_SCENARIO_SNAPSHOT" for r in reports)


def test_computes_mos_when_price_present() -> None:
    runner = LongHorizonValueRunner()
    intents, _ = runner._apply_valuation_scenario_layer(
        watchlist=[{"symbol": "AAPL"}],
        intents=[_intent("BUY")],
        context={
            "price_by_symbol": {"AAPL": 100.0},
            "intrinsic_value_by_symbol": {"AAPL": {"BASE": 130.0, "BEAR": 90.0, "BULL": 170.0}},
            "scenario_weights": {"BASE": 0.5, "BEAR": 0.25, "BULL": 0.25},
        },
    )

    assert getattr(intents[0], "valuation_mos") == 0.3


@pytest.mark.parametrize(("intrinsic", "expected"), [(115., False), (120., False), (129., False), (130., True), (131., True)])
@pytest.mark.parametrize("watchlist", [[{"symbol": "AAPL"}], []], ids=["watchlist", "intent-only"])
def test_buy_gate_passed_threshold(intrinsic, expected, watchlist) -> None:
    runner = LongHorizonValueRunner()
    context = {
        "price_by_symbol": {"AAPL": 100.0},
        "intrinsic_value_by_symbol": {"AAPL": {"BASE": intrinsic, "BEAR": intrinsic, "BULL": intrinsic}},
        "scenario_weights": {"BASE": .5, "BEAR": .25, "BULL": .25},
    }
    intents, reports = runner._apply_valuation_scenario_layer(
        watchlist=watchlist,
        intents=[_intent("ADD")],
        context=context,
    )

    snapshots = [report for report in reports if report["status"] == "VALUATION_SCENARIO_SNAPSHOT"]
    assert len(snapshots) == 1
    assert snapshots[0]["buy_gate_passed"] is expected
    assert getattr(intents[0], "buy_gate_passed") is expected

    preview = runner.run({**context, "watchlist": [{"symbol": "AAPL"}], "mode": "SIM", "session_label": "CLOSED"})
    snapshot = next(report for report in preview["reports"] if report["status"] == "VALUATION_SCENARIO_SNAPSHOT")
    assert snapshot["buy_gate_passed"] is expected
    assert preview["trade_intents"] == []


@pytest.mark.parametrize(("price", "scenarios", "weights", "band", "expected"), [
    pytest.param(23.0, {"BASE": 29.9, "BEAR": 25.9, "BULL": 33.9},
                 {"BASE": .5, "BEAR": .25, "BULL": .25}, "STRONG_BUY_MOS", True,
                 id="weighted-exact-boundary"),
    pytest.param(10.11, {"BASE": 13.142999999999999}, {"BASE": 1.0}, "BUY_MOS", False,
                 id="just-below-boundary"),
    pytest.param(10.11, {"BASE": 13.143000000000002}, {"BASE": 1.0}, "STRONG_BUY_MOS", True,
                 id="just-above-boundary"),
])
def test_valuation_preview_compares_the_exact_margin_boundary(price, scenarios, weights, band, expected):
    result = LongHorizonValueRunner().run({
        "watchlist": [{"symbol": "AAPL"}],
        "mode": "SIM",
        "session_label": "CLOSED",
        "price_by_symbol": {"AAPL": price},
        "intrinsic_value_by_symbol": {"AAPL": scenarios},
        "scenario_weights": weights,
    })
    snapshot = next(report for report in result["reports"] if report["status"] == "VALUATION_SCENARIO_SNAPSHOT")
    assert snapshot["band"] == band
    assert snapshot["buy_gate_passed"] is expected
    assert result["trade_intents"] == []


def test_missing_intrinsic_data_emits_report_without_crash() -> None:
    runner = LongHorizonValueRunner()
    intents, reports = runner._apply_valuation_scenario_layer(
        watchlist=[{"symbol": "AAPL"}],
        intents=[_intent("BUY")],
        context={"price_by_symbol": {"AAPL": 100.0}},
    )

    assert len(intents) == 1
    assert not hasattr(intents[0], "buy_gate_passed")
    assert any(r.get("status") == "VALUATION_DATA_MISSING" and r.get("symbol") == "AAPL" for r in reports)


@pytest.mark.parametrize("mode", ["SIM", "PAPER"])
def test_preview_reports_missing_valuation_once_per_symbol(mode):
    result = LongHorizonValueRunner().run({
        "watchlist": [{"symbol": "AAPL"}, {"symbol": "aapl"}, {"symbol": "MSFT"}],
        "mode": mode,
        "session_label": "CLOSED",
        "intrinsic_value_by_symbol": {"MSFT": {"BASE": 120., "BEAR": 110., "BULL": 130.}},
        "price_by_symbol": {"MSFT": 100.},
    })

    missing = [row for row in result["reports"] if row["status"] == "VALUATION_DATA_MISSING"]
    assert [row["symbol"] for row in missing] == ["AAPL"]
    snapshots = [row for row in result["reports"] if row["status"] == "VALUATION_SCENARIO_SNAPSHOT"]
    assert [row["symbol"] for row in snapshots] == ["MSFT"]
    assert result["trade_intents"] == []


def test_buy_intent_gets_valuation_fields() -> None:
    runner = LongHorizonValueRunner()
    intents, _ = runner._apply_valuation_scenario_layer(
        watchlist=[{"symbol": "AAPL"}],
        intents=[_intent("BUY")],
        context={
            "last_price_by_symbol": {"AAPL": 100.0},
            "intrinsic_value_by_symbol": {"AAPL": {"BASE": 120.0, "BEAR": 110.0, "BULL": 130.0}},
        },
    )

    assert hasattr(intents[0], "valuation_weighted_intrinsic")
    assert hasattr(intents[0], "valuation_mos")
    assert hasattr(intents[0], "valuation_band")
    assert hasattr(intents[0], "valuation_scenarios")


def test_sell_and_trim_do_not_get_valuation_fields() -> None:
    runner = LongHorizonValueRunner()
    sell_intent = _intent("SELL")
    trim_intent = _intent("TRIM")

    intents, reports = runner._apply_valuation_scenario_layer(
        watchlist=[{"symbol": "AAPL"}],
        intents=[sell_intent, trim_intent],
        context={
            "price_by_symbol": {"AAPL": 100.0},
            "intrinsic_value_by_symbol": {"AAPL": {"BASE": 120.0, "BEAR": 110.0, "BULL": 130.0}},
        },
    )

    assert len(intents) == 2
    assert not hasattr(intents[0], "valuation_weighted_intrinsic")
    assert not hasattr(intents[1], "valuation_weighted_intrinsic")
    assert any(r.get("status") == "VALUATION_SCENARIO_SNAPSHOT" for r in reports)


@pytest.mark.parametrize("changes, invalid_field", [
    pytest.param({"intrinsic_value_by_symbol": {"AAPL": {"BASE": float("inf"), "BEAR": 90., "BULL": 170.}}},
                 "intrinsic_value_by_symbol", id="infinite-intrinsic"),
    pytest.param({"intrinsic_value_by_symbol": {"AAPL": {"BASE": 300., "BEAR": "unknown", "BULL": 300.}}},
                 "intrinsic_value_by_symbol", id="malformed-bear"),
    pytest.param({"price_by_symbol": {"AAPL": True}}, "price_by_symbol", id="boolean-price"),
    pytest.param({"price_by_symbol": [100.], "last_price_by_symbol": {"AAPL": 100.}},
                 "price_by_symbol", id="malformed-primary-price-map-with-legacy-fallback"),
    pytest.param({"price_by_symbol": None, "last_price_by_symbol": 100.},
                 "last_price_by_symbol", id="malformed-legacy-price-map"),
    pytest.param({"price_by_symbol": None, "last_price_by_symbol": {"AAPL": 0.}},
                 "last_price_by_symbol", id="nonpositive-legacy-price"),
    pytest.param({"price_by_symbol": {"AAPL": 10 ** 400}}, "price_by_symbol", id="unrepresentable-price"),
    pytest.param({"scenario_weights": {"BASE": .5, "BEAR": float("nan"), "BULL": .5}},
                 "scenario_weights", id="invalid-weight"),
    pytest.param({"scenario_weights": {"BASE": "1", "BEAR": "1e-400"}},
                 "scenario_weights", id="weight-underflow"),
    pytest.param({"scenario_weights": {"BASE": 1e308, "BEAR": 1e308}},
                 "scenario_weights", id="weight-total-overflow"),
    pytest.param(
        {"price_by_symbol": {"AAPL": .01},
         "intrinsic_value_by_symbol": {"AAPL": {"BASE": 1e308, "BEAR": 1e308, "BULL": 1e308}}},
        "implied_margin_of_safety", id="margin-overflow",
    ),
])
def test_runner_refuses_unusable_valuation_numbers(changes, invalid_field):
    context = {
        "watchlist": [{"symbol": "AAPL"}],
        "mode": "SIM",
        "session_label": "CLOSED",
        "price_by_symbol": {"AAPL": 100.},
        "intrinsic_value_by_symbol": {"AAPL": {"BASE": 130., "BEAR": 90., "BULL": 170.}},
        **changes,
    }

    result = LongHorizonValueRunner().run(context)

    assert result["trade_intents"] == []
    assert any(report["status"] == "VALUATION_DATA_MISSING" and invalid_field in report["missing"]
               for report in result["reports"])
    assert not any(report["status"] == "VALUATION_SCENARIO_SNAPSHOT" for report in result["reports"])


def test_runner_preserves_finite_diagnostics_and_reports_unknown_unsupplied_price():
    result = LongHorizonValueRunner().run({
        "watchlist": [{"symbol": "AAPL"}, {"symbol": "MSFT"}], "mode": "SIM", "session_label": "CLOSED",
        "price_by_symbol": {"AAPL": "100.0"},
        "intrinsic_value_by_symbol": {
            "AAPL": {"BASE": "130.0", "BEAR": "90.0", "BULL": "170.0"},
            "MSFT": {"BASE": 130., "BEAR": 90., "BULL": 170.},
        },
        "scenario_weights": {"BASE": "0.5", "BEAR": "0.25", "BULL": "0.25"},
    })
    snapshots = {report["symbol"]: report for report in result["reports"]
                 if report["status"] == "VALUATION_SCENARIO_SNAPSHOT"}
    assert snapshots["AAPL"]["weighted_intrinsic"] == 130.
    assert snapshots["AAPL"]["mos"] == .3 and snapshots["AAPL"]["buy_gate_passed"] is True
    assert snapshots["MSFT"]["mos"] is None and snapshots["MSFT"]["band"] == "UNKNOWN_PRICE"
    assert snapshots["MSFT"]["buy_gate_passed"] is False
    assert result["trade_intents"] == []


@pytest.mark.parametrize("price, intrinsic", [
    ("100.000000000000001", "130.00"),
    ("100.00", "129.999999999999999"),
], ids=["price-just-above-cutoff", "intrinsic-just-below-cutoff"])
def test_p04_diagnostic_buy_band_uses_original_decimal_inputs(price, intrinsic):
    result = LongHorizonValueRunner().run({
        "watchlist": [{"symbol": "AAPL"}], "mode": "SIM", "session_label": "CLOSED",
        "price_by_symbol": {"AAPL": price},
        "intrinsic_value_by_symbol": {"AAPL": {"BASE": intrinsic}},
        "scenario_weights": {"BASE": "1.0"},
    })

    snapshot, = [report for report in result["reports"] if report["status"] == "VALUATION_SCENARIO_SNAPSHOT"]
    assert snapshot["band"] == "BUY_MOS" and snapshot["buy_gate_passed"] is False
    assert result["trade_intents"] == []


@pytest.mark.parametrize("symbol", ["AaPl", " AaPl "])
def test_valuation_maps_bind_to_the_same_canonical_watchlist_symbol(symbol):
    result = LongHorizonValueRunner().run({
        "watchlist": [{"symbol": symbol}, {"symbol": "AAPL"}],
        "mode": "SIM",
        "session_label": "CLOSED",
        "price_by_symbol": {"aapl": 100.},
        "intrinsic_value_by_symbol": {"aApL": {"BASE": 140., "BEAR": 100., "BULL": 180.}},
        "scenario_weights": {"BASE": .5, "BEAR": .25, "BULL": .25},
    })

    snapshots = [report for report in result["reports"] if report["status"] == "VALUATION_SCENARIO_SNAPSHOT"]
    assert len(snapshots) == 1
    assert snapshots[0]["symbol"] == "AAPL"
    assert snapshots[0]["price"] == 100.
    assert snapshots[0]["buy_gate_passed"] is True
    assert not any(report["status"] == "VALUATION_DATA_MISSING" for report in result["reports"])
    assert result["trade_intents"] == []


@pytest.mark.parametrize("field", ["price_by_symbol", "last_price_by_symbol", "intrinsic_value_by_symbol"])
@pytest.mark.parametrize("alias", ["aapl", " aapl "])
def test_valuation_maps_refuse_conflicting_case_aliases(field, alias):
    intrinsic = {"BASE": 140., "BEAR": 100., "BULL": 180.}
    context = {
        "watchlist": [{"symbol": "AAPL"}],
        "mode": "SIM",
        "session_label": "CLOSED",
        "intrinsic_value_by_symbol": {"AAPL": intrinsic},
        "scenario_weights": {"BASE": .5, "BEAR": .25, "BULL": .25},
    }
    if field == "intrinsic_value_by_symbol":
        context[field][alias] = {"BASE": 90., "BEAR": 80., "BULL": 100.}
        context["price_by_symbol"] = {"AAPL": 100.}
    else:
        context[field] = {"AAPL": 100., alias: 150.}

    result = LongHorizonValueRunner().run(context)

    assert result["trade_intents"] == []
    assert any(report["status"] == "VALUATION_DATA_MISSING" and report["missing"] == [field]
               for report in result["reports"])
    assert not any(report["status"] == "VALUATION_SCENARIO_SNAPSHOT" for report in result["reports"])


@pytest.mark.parametrize("intrinsic,weights,missing", [
    pytest.param({"BASE": 130., "BEAR": 90., "BULL": 170.}, {}, "scenario_weights", id="empty-supplied-weights"),
    ({"BASE": 130., "BEAR": 90., "BULL": 170.}, {"BASE": 0., "BEAR": 0.}, "scenario_weights"),
    ({"BASE": 130., "BEAR": 90., "BULL": 170.}, {"BASE": 1., "OUTSIDE": 1.}, "scenario_weights"),
    pytest.param({"BASE": 130., "BEAR": 90., "BULL": 170.}, {"BASE": 1., "OUTSIDE": 0.},
                 "scenario_weights", id="unconfigured-zero-weight"),
    ({"BASE": 130., "BEAR": 90., "BULL": 170.}, {"BASE": 1., "base": 2.}, "scenario_weights"),
    ({"BASE": 130., "BULL": 170.}, {"BASE": 1., "BEAR": 1.}, "intrinsic_value_by_symbol"),
    ({"BASE": 130., "BULL": 170.}, None, "intrinsic_value_by_symbol"),
    ({"BASE": 130., "BULL": 170.}, {"BASE": 1e308, "BEAR": 5e-324}, "intrinsic_value_by_symbol"),
    ({"BASE": 130., "base": 140., "BEAR": 90., "BULL": 170.}, None, "intrinsic_value_by_symbol"),
    ({"UNREVIEWED": 300.}, None, "intrinsic_value_by_symbol"),
    ({"UNREVIEWED": 300.}, {"UNREVIEWED": 1.}, "intrinsic_value_by_symbol"),
])
def test_p04_runner_refuses_unpriced_or_invalid_scenario_weights(intrinsic, weights, missing):
    result = LongHorizonValueRunner().run({
        "watchlist": [{"symbol": "AAPL"}], "mode": "SIM", "session_label": "CLOSED",
        "price_by_symbol": {"AAPL": 100.},
        "intrinsic_value_by_symbol": {"AAPL": intrinsic},
        "scenario_weights": weights,
    })
    assert result["trade_intents"] == []
    assert any(r["status"] == "VALUATION_DATA_MISSING" and missing in r["missing"]
               for r in result["reports"])
    assert not any(r["status"] == "VALUATION_SCENARIO_SNAPSHOT" for r in result["reports"])


def test_p04_runner_allows_zero_weight_for_an_unpriced_scenario():
    result = LongHorizonValueRunner().run({
        "watchlist": [{"symbol": "AAPL"}], "mode": "SIM", "session_label": "CLOSED",
        "price_by_symbol": {"AAPL": 100.},
        "intrinsic_value_by_symbol": {"AAPL": {"BASE": 130., "BULL": 170.}},
        "scenario_weights": {"BASE": 2., "BULL": 2., "BEAR": 0.},
    })
    snapshots = [r for r in result["reports"] if r["status"] == "VALUATION_SCENARIO_SNAPSHOT"]
    assert len(snapshots) == 1
    assert snapshots[0]["weighted_intrinsic"] == 150.
    assert result["trade_intents"] == []


@pytest.mark.parametrize("bad_symbol", [123, True, ["AAPL"], "  "], ids=["integer", "bool", "list", "blank"])
def test_valuation_preview_skips_a_malformed_symbol_before_selecting_the_first_diagnostic(bad_symbol):
    runner = LongHorizonValueRunner()
    context = {
        "mode": "SIM", "session_label": "CLOSED",
        "price_by_symbol": {"AAPL": 100.},
        "intrinsic_value_by_symbol": {"AAPL": {"BASE": 140., "BEAR": 100., "BULL": 180.}},
        "scenario_weights": {"BASE": .5, "BEAR": .25, "BULL": .25},
    }
    invalid = {"symbol": bad_symbol}
    empty = runner.run({**context, "watchlist": [invalid]})
    assert empty["trade_intents"] == []
    assert not any(row["status"] in {
        "FALLBACK_DIAGNOSTIC", "VALUATION_SCENARIO_SNAPSHOT", "VALUATION_DATA_MISSING",
    } for row in empty["reports"])
    assert any(row["status"] == "NO_SYMBOLS" for row in empty["reports"])

    result = runner.run({**context, "watchlist": [invalid, {"symbol": "AAPL"}]})
    assert result["trade_intents"] == []
    assert [row["symbol"] for row in result["reports"] if row["status"] == "FALLBACK_DIAGNOSTIC"] == ["AAPL"]
    assert [row["symbol"] for row in result["reports"] if row["status"] == "VALUATION_SCENARIO_SNAPSHOT"] == ["AAPL"]


@pytest.mark.parametrize("bad_flags", [True, "STALE", [[]], {"STALE": True}],
                         ids=["bool", "text", "nested", "mapping"])
@pytest.mark.parametrize("row_type", [dict, SimpleNamespace], ids=["mapping", "scanner-object"])
def test_invalid_quality_flags_do_not_abort_or_occupy_the_p04_preview(bad_flags, row_type):
    result = LongHorizonValueRunner().run({
        "mode": "SIM", "session_label": "CLOSED",
        "watchlist": [row_type(symbol="BAD", data_quality_flags=bad_flags), row_type(symbol="AAPL")],
    })
    assert result["trade_intents"] == []
    assert [row["symbol"] for row in result["reports"] if row["status"] == "INVALID_WATCHLIST_QUALITY_FLAGS"] == ["BAD"]
    assert [row["symbol"] for row in result["reports"] if row["status"] == "FALLBACK_DIAGNOSTIC"] == ["AAPL"]


@pytest.mark.parametrize("weights", [None, {"BASE": 1, "BULL": 1}])
def test_duplicate_policy_scenario_refuses_ambiguous_weighting(weights):
    from src.strategies.long_horizon_value.valuation_engine import compute_valuation_snapshot
    context = {"price_by_symbol": {"AAPL": 100}, "scenario_weights": weights,
               "intrinsic_value_by_symbol": {"AAPL": {"BASE": 120, "BULL": 150}}}
    value, missing = compute_valuation_snapshot(symbol="AAPL", context=context,
                                                default_scenarios=("BASE", "base", "BULL"))
    assert value is None and missing == ["scenario_set"]
