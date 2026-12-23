from test_ross_wave_plan import trial
from src.strategies.ross_momentum.outcome_distribution import landmarks, predict, walk_forward
import pytest


def sample(points):
    x = trial(points)
    x.update(phase="RTH", day="2026-12-22")
    return landmarks(x)


def history(m, values):
    return [
        dict(
            m,
            day=f"2026-12-{i % 5 + 1:02}",
            labels={k: ("STOP" if v <= 0 else "TARGET", v, 1) for k, v in values.items()},
        )
        for i in range(30)
    ]


def test_missing_and_gap():
    m = sample([(1, 112, 113), (4, 150, 151)])[0]
    assert m["labels"][1][0] == "UNKNOWN"
    assert predict(m, [m])["reason"] == "NO_PRIOR_MATCHES"
    past = history(m, {1: 1, 2: 2, 3: 3})
    for p in past[:4]:
        p["labels"][3] = ("UNKNOWN", None, None)
    f = predict(m, past)
    assert f["matched"] == 26 and f["decision"] == "ABSTAIN"
    assert f["options"][3]["probabilities"]["UNKNOWN"] == pytest.approx(4 / 30)


@pytest.mark.parametrize(
    "values,decision,target",
    [
        ({1: 1, 2: -1, 3: -1}, "ENTER_SIM", 1),
        ({1: 1, 2: 2, 3: 3}, "ENTER_SIM", 3),
        ({1: -1, 2: -1, 3: -1}, "SKIP", None),
    ],
)
def test_alternatives(values, decision, target):
    m = sample([(1, 95, None)])[0]
    f = predict(m, history(m, values))
    assert (f["decision"], f.get("target_r")) == (decision, target)
    assert not f["execution_allowed"]
    assert predict(m, history(m, values), 100)["decision"] == "SKIP"


def test_runner():
    marks = sample([(1, 121, 122), (2, 108, None)])
    m = marks[4]
    assert m["labels"][2][:2] == ("STOP", -0.3)
    assert predict(m, history(m, {2: 2, 3: 3}))["decision"] == "HOLD_RUNNER"
    assert predict(m, history(m, {2: 0, 3: 0}))["decision"] == "TAKE_PROFIT"
    assert len(sample([(1, 98, None), (2, 121, 122)])) == 4


def test_walk_forward():
    m = sample([(1, 99, None)])[0]
    old = history(m, {1: 1, 2: 2, 3: 3})
    row = dict(entry="z")
    out = walk_forward([(dict(entry="a"), old), (row, [m])])
    assert row["distributions"][0]["forecast"]["history"] == 30
    assert out["brier"]
    assert predict(m, old) == predict(
        dict(m, labels={k: ("TIME", 0, 10) for k in m["labels"]}), old + [m]
    )
    assert not predict(m, [dict(p, key=("ETF", *p["key"][1:])) for p in old])["history"]


def test_unknown_fallback_and_locked_entry():
    x = trial([])
    x.update(phase="RTH", day="2026-12-22", spread=0)
    assert landmarks(x) == []
    m = sample([(1, 121, 122)])[4]
    assert predict(m, [])["decision"] == "KEEP_EXISTING_PROTECTION"
