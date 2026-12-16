from datetime import date, datetime, time, timedelta
from dataclasses import replace
from math import exp, nextafter
import json
from zoneinfo import ZoneInfo
import pytest

from src.strategies.regime_adaptive_meta_allocator.latent_regimes import LatentClose, LatentReceipt, classify
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay

NY = ZoneInfo("America/New_York")


def sample(monkeypatch, move, cutoff=date(2026,11,3)):
    configure_measured_replay(monkeypatch, "regime_adaptive_meta_allocator",
        MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-09-01", "2026-11-06")),
        MARKET_HOLIDAYS=set(), MARKET_HALF_DAYS=set())
    d = date(2026,10,1)
    closes = []
    while d < cutoff:
        if d.weekday() < 5:
            at = datetime.combine(d, time(16), NY)
            closes.append(LatentClose(900, at, at, 100.))
        d += timedelta(days=1)
    closes[-1] = replace(closes[-1], adjusted_close=100*exp(move))
    snapshot = LatentReceipt(900, "dated benchmark", closes[0].at-timedelta(days=1), tuple(closes))
    return snapshot, datetime.combine(cutoff,time(9,35),NY)


@pytest.mark.parametrize("method,move,expected",[
    ("HMM_CALM_POSTERIOR",0,"RISK_ON"), ("HMM_STRESS_POSTERIOR",-.08,"RISK_OFF"),
    ("CUSUM_UPSHIFT",.06,"RISK_ON"), ("CUSUM_DOWNSHIFT",-.06,"RISK_OFF")])
def test_causal_signals(monkeypatch,method,move,expected):
    model,now = sample(monkeypatch,move)
    assert classify(method,model,as_of=now) == expected
    future = LatentClose(900,now+timedelta(days=1),now+timedelta(days=1),.01)
    assert classify(method,replace(model,closes=(*model.closes,future)),as_of=now) == expected
    assert classify(method,replace(model,closes=model.closes[1:-2]+model.closes[-1:]),as_of=now) is None
    assert classify(method,replace(model,declared_at=now),as_of=now) is None
    assert classify(method,replace(model,con_id=991),as_of=now) is None


def test_cusum_reset_and_ambiguity(monkeypatch):
    model,now = sample(monkeypatch,0)
    assert classify("CUSUM_DOWNSHIFT",model,as_of=now) is None
    known = list(model.closes)
    for i in (-2,-1):
        known[i] = replace(known[i], adjusted_close=95.)
    assert classify("CUSUM_DOWNSHIFT",replace(model,closes=tuple(known)),as_of=now) is None
    assert classify("HMM_STRESS_POSTERIOR",replace(model,calm_sigma=.08),as_of=now) is None


def test_malformed_input_fails_without_numeric_overflow(monkeypatch):
    model,now = sample(monkeypatch,0)
    assert classify([],model,as_of=now) is None
    assert classify("HMM_CALM_POSTERIOR",replace(model,calm_sigma=10**1000),as_of=now) is None


@pytest.mark.parametrize(("shock_at", "method", "expected"), [
    (1, "HMM_CALM_POSTERIOR", "RISK_ON"),
    (2, "HMM_STRESS_POSTERIOR", "RISK_OFF"),
])
def test_hmm_nearly_certain_switches_keep_both_states(monkeypatch, shock_at, method, expected):
    model, now = sample(monkeypatch, 0)
    shifted_close = 100 * exp(.08)
    closes = (*model.closes[:shock_at], *(
        replace(mark, adjusted_close=shifted_close) for mark in model.closes[shock_at:]
    ))
    stay = nextafter(0.0, 1.0)
    model = replace(model, closes=closes, calm_stay=stay, stress_stay=stay)

    # The shock establishes stress. Subsequent flat sessions alternate states.
    assert classify(method, model, as_of=now) == expected


@pytest.mark.parametrize(("contract_id", "alias"), [(900, 900.0), (1, True)])
def test_latent_close_requires_literal_integer_contract_id(monkeypatch, contract_id, alias):
    model, now = sample(monkeypatch, 0)
    marks = tuple(replace(mark, con_id=contract_id) for mark in model.closes)
    model = replace(model, con_id=contract_id, closes=marks)
    method = "HMM_CALM_POSTERIOR"

    assert classify(method, model, as_of=now) == "RISK_ON"
    foreign = (*marks[:-1], replace(marks[-1], con_id=contract_id + 1))
    assert classify(method, replace(model, closes=foreign), as_of=now) is None
    malformed = (*marks[:-1], replace(marks[-1], con_id=alias))
    assert classify(method, replace(model, closes=malformed), as_of=now) is None
