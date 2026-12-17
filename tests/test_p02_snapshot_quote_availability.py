"""Quote availability at the registered P02 candidate dispatch."""

from dataclasses import replace
from datetime import datetime, timezone

import pytest

from src.config.runtime_config import RunMode
from src.domain.market_snapshot import MarketSnapshot
from src.strategy.strategy_runner import StrategyRunner
from test_strategy_runner_strategy_isolation import config, configure, eligible_candidate


NOW = datetime(2026, 11, 13, 16, 30, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("metadata", "available"),
    [
        pytest.param({}, True, id="legacy-without-receipt"),
        pytest.param({"field_availability": {"ask": False}}, False, id="missing-ask"),
        pytest.param({"field_availability": {"last": 1}}, False, id="non-boolean-last"),
        pytest.param({"field_availability": ["bid", "ask", "last"]}, False, id="invalid-availability-map"),
        pytest.param(
            {"field_availability": {"bid": True},
             "missing_fields_observed_at_utc": {"bid": NOW.isoformat()}},
            False,
            id="contradictory-bid-receipts",
        ),
        pytest.param({"missing_fields_observed_at_utc": None}, False, id="invalid-missing-fields-map"),
        pytest.param(
            {"field_availability": {"bid": True, "ask": True, "last": True, "volume": False},
             "missing_fields_observed_at_utc": {"volume": NOW.isoformat()}},
            True,
            id="missing-optional-volume",
        ),
    ],
)
def test_registered_p02_checks_snapshot_quote_availability(metadata, available, capsys):
    configure("statistical_intraday_momentum")
    snapshot = MarketSnapshot(
        symbol="TEST", last=100.0, bid=99.99, ask=100.01, asof_utc=NOW,
        market_timestamp_utc=NOW, timestamp_source="LAST_TRADE",
    )

    intents = StrategyRunner().process(
        strategy_key="statistical_intraday_momentum",
        watchlist=[eligible_candidate(), eligible_candidate(symbol="PEER")],
        snapshots={"TEST": replace(snapshot, **metadata)},
        session_label="RTH", timestamp_utc=NOW.isoformat(), mode=RunMode.SIM, session_phase="RTH_MID",
    )

    assert [intent.symbol for intent in intents] == (["TEST", "PEER"] if available else ["PEER"])
    if not available:
        assert "UNVERIFIED_SNAPSHOT_QUOTE_AVAILABILITY" in capsys.readouterr().out
