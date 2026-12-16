from copy import deepcopy
from dataclasses import replace
from datetime import timedelta

import pytest

from test_ross_contextual_selection import NOW, PRIOR, ROW, NEWS, snapshot
from src.strategies.ross_momentum.policy.contextual_selection import replay_watchlist


def rejected():
    return dict(ROW, catalyst_status="DATA_UNAVAILABLE", observed_at_utc=NOW,
                focus_drop_reason="DROP_CATALYST_UNAVAILABLE")


def test_watch_replay_preserves_authority_and_isolates_bad_evidence():
    watch = [dict(ROW, symbol=s) for s in ("IN_FOCUS", "BAD", "NO_CHART")] + [rejected()]
    focus = watch[:1]
    before = deepcopy(watch)
    results = replay_watchlist(watch, focus, {"BAD": None, "TEST": {"acquisition_health": "degraded"}},
                               {"TEST": snapshot()}, as_of=NOW, costs={"TEST": .01}, cycle=9)
    assert [r["replay_status"] for r in results] == ["ERROR", "MISSING_INPUTS", "EVALUATED"]
    assert watch == before and focus == before[:1]
    candidate = results[-1]
    assert candidate["technical_review"] and not candidate["shadow_focus"]
    assert candidate["cycle"] == 9 and candidate["actual_drop"] == "DROP_CATALYST_UNAVAILABLE"
    assert candidate["missing"] == ["catalyst"] and not candidate["focused"]


@pytest.mark.parametrize("patch", [{"symbol": "OTHER"}, {"observed_at_utc": NOW + timedelta(seconds=1)}])
def test_watch_clock_and_symbol(patch):
    result, = replay_watchlist([rejected()], [], {}, {"TEST": replace(snapshot(), **patch)},
                               as_of=NOW, costs={"TEST": .01})
    assert result["replay_status"] == "INVALID_INPUTS"
    assert not result["technical_review"]


def test_prior_and_cost_bound_to_symbol():
    row = dict(ROW, catalyst_status="ABSENT")
    def check(key):
        result, = replay_watchlist([row], [], {"TEST": NEWS}, {"TEST": snapshot()}, as_of=NOW,
                                   costs={key: .01}, priors={key: PRIOR})
        return result["shadow_focus"]
    assert check("TEST")
    assert not check("OTHER")


@pytest.mark.parametrize("flags,expected", [
    (["NEWS_DELAYED"], True),
    (["NEWS_DELAYED", "MD_STALE"], False),
    (["VOLUME_UNIT_UNVERIFIED"], False),
])
def test_read_only_trace_replays_only_same_clock_with_news_delay(flags, expected, capsys):
    import json
    from src.strategies.ross_momentum.policy.contextual_selection import emit_snapshot
    row = dict(rejected(), data_quality_flags=["NEWS_DELAYED"])
    inputs = replace(snapshot(), data_quality_flags=flags)
    emit_snapshot([row], [row], [], {"TEST": {"acquisition_health": "degraded"}},
                  mode="READ_ONLY", policy="ROSS_MOMENTUM", strategy="ross_momentum",
                  mock=False, cycle=7, inputs_by_symbol={"TEST": inputs},
                  as_of=NOW, costs={"TEST": .01})
    result = json.loads(capsys.readouterr().out.split("[ROSS][SHADOW_V1] ", 1)[1])
    assert result["replay_status"] == ("EVALUATED" if expected else "INVALID_INPUTS")
    assert result["technical_review"] is expected
    assert result["decision"] == "RECOVER_DATA"
    assert result["actual_drop"] == "DROP_CATALYST_UNAVAILABLE"
    assert not result["focused"] and not result["shadow_focus"]
    assert inputs.data_quality_flags == flags
