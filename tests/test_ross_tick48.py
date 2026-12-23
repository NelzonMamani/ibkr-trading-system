import json
from datetime import datetime, timedelta, timezone
import pytest
from src.strategies.ross_momentum.observation_pulse import decode_print, rejected_print, Pulse
from src.strategies.ross_momentum.volume_review import evidence_at
from src.strategies.ross_momentum.impulse_exits import simulate, path
from test_ross_level1_pressure import book
from test_ross_impulse_exits import trial, T
from test_ross_mdc_pulse import QuoteJournal, row

S = "701.28;1;1348075471534;67854;701.46918464;true"
A = datetime.fromtimestamp(1348075471.534, timezone.utc)


@pytest.mark.parametrize(
    "value",
    [
        S,
        S + ";",
        S.replace("true", " True "),
        S.replace("true", "1"),
        S.replace("701.46918464", "701.469184643456789"),
        S.replace("67854", "6.7854E4"),
    ],
)
def test_valid(value):
    v, e = decode_print(value, A)
    assert not e and json.loads(v)["fresh"] and json.loads(v)["single"]


@pytest.mark.parametrize(
    "value,reason",
    [
        ("", "EMPTY"),
        (S + ";x", "FIELDS"),
        (S.replace("true", "2"), "FLAG"),
        (S.replace("701.28", "0"), "PRICE"),
        (S.replace("67854", "NaN"), "TOTAL"),
        (S.replace("1348075471534", "1348075471"), "MILLISECONDS"),
    ],
)
def test_invalid(value, reason):
    assert decode_print(value, A) == (None, reason)
    assert json.loads(rejected_print("secret", reason))["sample"] is None


def test_stale_future():
    for seconds in (-1, 2.1):
        assert not json.loads(decode_print(S, A + timedelta(seconds=seconds))[0])["fresh"]


def test_delta():
    p = Pulse()
    j = QuoteJournal(15)
    for i in range(4):
        t = T + timedelta(seconds=i)
        if i == 2:
            j.record(row, "rt_rejected", rejected_print("", "EMPTY"), t)
        j.record(row, "raw_volume", str(i + 20), t)
        v = decode_print(f"3;0;{int(t.timestamp() * 1000)};{2000 + i * 100};3;false", t)[0]
        j.record(row, "rt_volume", v, t)
    p.observe(j.drain())
    assert p.totals["delta_rt100"] == 2 and p.totals["zero_size_raw"] == 4
    assert p.totals["rejected_EMPTY"] == 1


def test_conflict():
    key = dict(symbol="VBIO", con_id=949785966)
    r = dict(
        **key,
        closed_minutes=2,
        phase_volume="501",  # Integral shares with fractional ADV20
        adv20="100.2",
        rvol="5",
        at_least_5x=True,
        through_utc=T.isoformat(),
        phase_available_utc=T.isoformat(),
        available_utc=T.isoformat(),
    )
    later = dict(
        r,
        adv20="200.4",
        rvol="2.5",
        at_least_5x=False,
        available_utc=(T + timedelta(seconds=1)).isoformat(),
    )
    assert evidence_at([later, r], key, T)["rvol"] == "5"
    assert (
        evidence_at([r, later], key, T + timedelta(seconds=1))["rvol_block"]
        == "CONFLICTING_RVOL_WITNESSES"
    )
    assert evidence_at([dict(r, rvol="50")], key, T)["rvol"] is None


def test_liquidity_guard():
    p = book([("bid_size", 10)])
    assert p.at(T + timedelta(seconds=0.5), 100)["bid_depleted"]
    assert not p.at(T + timedelta(seconds=3), 100)
    x = trial([(1, 99, 101), (2, 88, None)])
    h = path(x)
    h[0]["signals"].update(bid_depleted=True)
    assert simulate(x, h, "liquidity_guard")["reason"] == "STOP"
    h[0]["signals"]["ask_pressure"] = True
    assert simulate(x, h, "liquidity_guard")["reason"] == "BID_DEPLETION"
