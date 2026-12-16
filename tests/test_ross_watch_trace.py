from copy import deepcopy
import json

import pytest

from src.config.runtime_config import RunMode
from src.core.acquisition import AcquisitionCancelled
from src.scanner import scanner_runner, ross_watch_history
from scripts.certification.ross_shadow_summary import summarize
from test_ross_watch_chart import BARS, NOW, ROW


def trace(monkeypatch, fetch, **override):
    monkeypatch.setattr(ross_watch_history, "acquire_watch_history", fetch)
    monkeypatch.setattr(scanner_runner, "_utc_now", lambda: NOW)
    row = dict(ROW, universe_rank=1, pct_change=15, float_shares=1500000,
               expected_phase_volume=10000, scanner_rvol=15, volume=150000,
               focus_drop_reason="DROP_CATALYST_UNAVAILABLE",
               data_quality_flags=["VOLUME_UNIT_UNVERIFIED","VOLUME_UNVERIFIED_READ_ONLY_DIAGNOSTIC","NEWS_DELAYED"],
               volume_evidence={"unit_unverified_reason": "ROSS_VOLUME_CALIBRATION_CONTRACT_MISMATCH"})
    before = deepcopy(row)
    args = dict(run_mode=RunMode.READ_ONLY, policy="ROSS_MOMENTUM", strategy="ross_momentum",
                mock=False, cycle=3, drop_ledger={}, provider=object(), market_data_client=object(),
                deadline_s=None, inputs=None, as_of=None, costs=None, priors=None)
    scanner_runner._trace_ross_watch([row], [row], override.pop("focus", []),
            {"TEST": {"acquisition_health": "degraded"}}, **{**args, **override})
    assert row == before


def test_chart_evidence_with_unverified_units_does_not_promote(monkeypatch, capsys):
    def fetch(watch, focus, **kwargs):
        assert kwargs["as_of"] == NOW
        return {"TEST": BARS}, "COMPLETE_BARS"

    trace(monkeypatch, fetch)
    lines = capsys.readouterr().out.splitlines()
    result, = [json.loads(x.partition(" ")[2]) for x in lines if x.startswith("[ROSS][SHADOW_V1] ")]
    assert result["replay_status"] == "EVALUATED" and result["chart"]["breakout"]
    assert result["missing"] == ["rvol", "catalyst"]
    assert result["pillars"]["rvol"]["unit_unverified_reason"] == "ROSS_VOLUME_CALIBRATION_CONTRACT_MISMATCH"
    assert not result["chart"]["costs_available"] and not result["chart"]["room_after_costs"]
    assert not result["technical_review"] and not result["focused"] and not result["shadow_focus"]
    assert summarize(lines)["watch_only_replay_status"]["EVALUATED"] == 1


@pytest.mark.parametrize("override", [
    {"run_mode": RunMode.LIVE}, {"run_mode": RunMode.PAPER}, {"run_mode": RunMode.SIM},
    {"mock": True}, {"inputs": {}}, {"market_data_client": None},
    {"focus": [{"symbol":"TEST"}]}, {"strategy": "other"}, {"policy": "other"},
])
def test_watch_request_is_subordinate(monkeypatch, override):
    trace(monkeypatch, lambda *a, **k: pytest.fail("unexpected fetch"), **override)


def test_failed_optional_chart_preserves_trace_and_cancellation(monkeypatch, capsys):
    def fail(*a, **k):
        raise TimeoutError()
    trace(monkeypatch, fail)
    assert '"replay_status":"MISSING_INPUTS"' in capsys.readouterr().out

    def stop(*a, **k):
        raise AcquisitionCancelled()
    with pytest.raises(AcquisitionCancelled):
        trace(monkeypatch, stop)
