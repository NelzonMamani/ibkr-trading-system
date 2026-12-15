from dataclasses import replace
from datetime import timedelta

import pytest

from test_ross_contextual_selection import NOW, PRIOR, ROW, NEWS, snapshot
from src.strategies.ross_momentum.policy.contextual_selection import replay


def result(inputs, prior=PRIOR, **values):
    row = dict(ROW, catalyst_status="ABSENT", **values)
    return replay(row, NEWS, inputs, as_of=NOW, prior=prior, round_trip_cost=.01)


@pytest.mark.parametrize("event", ["bad", None, NOW, NOW + timedelta(days=1), NOW.replace(tzinfo=None)])
def test_bad_event_does_not_supply_continuation(event):
    r = result(snapshot(), dict(PRIOR, event_at=event))
    assert not r["chart"]["prior_event"] and not r["chart"]["continuation"]
    assert r["decision"] == "NEEDS_CONTEXT"


@pytest.mark.parametrize("prior", ["bad", dict(PRIOR, observed_at_utc=NOW + timedelta(seconds=1)),
                                   dict(PRIOR, gain_pct=True), dict(PRIOR, high=float("nan"))])
def test_bad_prior(prior):
    assert not result(snapshot(), prior)["shadow_focus"]


@pytest.mark.parametrize("patch", [dict(close="2.28"), dict(volume=True), dict(timestamp="bad"),
                                   dict(timestamp=NOW), dict(timestamp=NOW-timedelta(seconds=61))])
def test_bad_bars(patch):
    inputs = snapshot()
    inputs.candles[-1] = replace(inputs.candles[-1], **patch)
    assert result(inputs)["chart"] is None


def test_binding_and_lookahead():
    inputs = snapshot()
    assert result(inputs)["shadow_focus"]
    assert result(inputs, observed_at_utc=NOW - timedelta(seconds=1))["chart"] is None
    assert result(replace(inputs, symbol=""), symbol="")["chart"] is None
    assert result(replace(inputs, levels=replace(inputs.levels, resistance_levels=(None, 3))))["chart"] is None
    inputs.candles.insert(0, replace(inputs.candles[0], timestamp=NOW))
    assert result(inputs)["chart"] is None
