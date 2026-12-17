"""Verify required quote receipts through registered measured SIM entries."""

from dataclasses import replace

import pytest

from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from test_opening_drive_strategy_modes import measured_opening
from test_support_resistance_replay import measured_channel
from test_vwap_reclaim_replay import measured_reclaim


@pytest.mark.parametrize(("strategy", "fixture"), [
    ("vwap_reclaim", "measured_reclaim"),
    ("support_resistance_channel", "measured_channel"),
])
@pytest.mark.parametrize(("metadata", "eligible"), [
    pytest.param({}, True, id="legacy"),
    pytest.param({"field_availability": {"ask": False}}, False, id="unavailable-ask"),
    pytest.param({"field_availability": {"last": 1}}, False, id="non-boolean-last"),
    pytest.param({"field_availability": ["bid", "ask"]}, False, id="invalid-availability"),
    pytest.param(
        {"field_availability": {"bid": True}, "missing_fields_observed_at_utc": {"bid": "retained"}},
        False, id="missing-bid",
    ),
    pytest.param({"missing_fields_observed_at_utc": None}, False, id="invalid-missing-fields"),
    pytest.param(
        {"field_availability": {"bid": True, "ask": True, "last": True, "volume": False},
         "missing_fields_observed_at_utc": {"volume": "retained"}},
        True, id="optional-volume",
    ),
])
def test_measured_replay_checks_quote_availability(strategy, fixture, metadata, eligible, request):
    replay, *_, snapshot, now = request.getfixturevalue(fixture)
    peer_id = replay.candidate.con_id + 1
    peer_identity = replace(replay.history.contract_identity, symbol="PEER", con_id=peer_id)
    peer = replace(
        replay,
        candidate=replace(replay.candidate, symbol="PEER", con_id=peer_id),
        history=replace(
            replay.history, contract_identity=peer_identity, dispatched_contract_identity=peer_identity,
        ),
    )
    quote = replace(snapshot, **metadata)
    peer_quote = replace(snapshot, symbol="PEER", con_id=peer_id)

    intents = StrategyRunner().process(
        strategy_key=strategy, watchlist=[replay, peer],
        snapshots={replay.symbol: quote, peer.symbol: peer_quote},
        session_label="RTH", timestamp_utc=now.isoformat(), mode=RunMode.SIM, session_phase="RTH_OPEN",
    )

    assert [intent.symbol for intent in intents] == ([replay.symbol, peer.symbol] if eligible else [peer.symbol])
