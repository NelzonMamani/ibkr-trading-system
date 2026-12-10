from datetime import datetime, time, timedelta, timezone
from dataclasses import replace
from math import exp
from zoneinfo import ZoneInfo
import json

import pytest
from src.strategies.pairs_divergence_reversion.walk_forward import PairFold, evaluate_folds
from src.strategies.pairs_divergence_reversion.paired_replay import LegQuote, ShortLocate
from test_pair_spread_reentry_research import paired_daily_closes
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_next_session_catalyst import receipt

HOLD = timedelta(minutes=10)


@pytest.fixture
def fold(paired_daily_closes, monkeypatch):
    pair, decision = paired_daily_closes
    configure_measured_replay(monkeypatch, "pairs_divergence_reversion",
                              MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-09-01", "2026-11-16")),
                              MARKET_HOLIDAYS=set(), MARKET_HALF_DAYS=set())
    end = pair.left.outcomes[-1].timestamp.date()
    days = sorted(end-timedelta(days=i) for i in range(50) if (end-timedelta(days=i)).weekday()<5)[-22:]
    closes = [datetime.combine(d, time(16), ZoneInfo("America/New_York")).astimezone(timezone.utc) for d in days]
    def make(leg, prices):
        def hist(series, stamps, values):
            bars = tuple(replace(series[0], open=p, close=p, high=p, low=p, timestamp=t)
                         for t,p in zip(stamps, values))
            dt = stamps[-1]+timedelta(minutes=1)
            return replace(series, bars=bars, request_dispatched_at_utc=dt.isoformat(),
                           completed_at_utc=(dt+timedelta(seconds=1)).isoformat())
        return replace(leg, formation=hist(leg.formation, closes[:-2], prices[:-2]),
                       outcomes=hist(leg.outcomes, closes[-2:], prices[-2:]))
    legs = (make(pair.left,[100*exp((1 if i%2 else -1)*.01) for i in range(20)] + [100,103]),
            make(pair.right,[100]*22))
    quotes = (LegQuote(42,decision,103,103.1,100,100),LegQuote(73,decision,99.9,100,100,100))
    exits = (replace(quotes[0],stamp=decision+HOLD,bid=101,ask=101.1),
             replace(quotes[1],stamp=decision+HOLD))
    return PairFold(closes[-3]+timedelta(minutes=2),decision,legs,quotes,exits,
                    (ShortLocate(42,decision,decision+timedelta(days=1),100,.1),))


def run(*folds):
    return evaluate_folds(folds,method="LOG_RATIO",family="SF_ZSCORE_EXTREME",
                          left_lots=10,right_lots=10,fee_per_share=.01,holding_period=HOLD)


def test_closed_fold_has_executable_both_sides_and_costs(fold):
    result, = run(fold)
    assert result.pair == (42,73) and result.status == "CLOSED"
    assert result.outcome.left_pnl == pytest.approx(19)
    assert result.outcome.right_pnl == pytest.approx(-1)
    assert result.outcome.commissions == pytest.approx(.4)
    assert 17 < result.outcome.net_pnl < 17.6


def test_rejections_preserved_and_no_future_exit_changes_entry(fold):
    assert run(replace(fold, locates=()))[0].status == "ENTRY_UNFILLED"
    assert run(replace(fold, exit_quotes=()))[0].status == "EXIT_UNRESOLVED"
    later = replace(fold, selected_at=fold.decision_at+HOLD*2, decision_at=fold.decision_at+HOLD*3)
    results = run(replace(fold, exit_quotes=()), later)
    assert results[-1].status == "PRIOR_EXIT_UNRESOLVED"


def test_reject_post_selection_and_overlapping_folds(fold):
    with pytest.raises(ValueError,match="precede"):
        run(replace(fold, selected_at=fold.legs[0].outcomes[0].timestamp))
    with pytest.raises(ValueError,match="overlap"):
        run(fold, fold)
    early = replace(fold,selected_at=fold.legs[0].formation[-1].timestamp)
    assert run(early)[0].status=="UNIVERSE_UNQUALIFIED"


def test_cli_round_trip_and_reject_unlabelled_input(tmp_path):
    import subprocess
    import sys
    command = [sys.executable, "-m", "tools.p15_walk_forward"]
    example = subprocess.run(command+["--print-example"], check=True, capture_output=True, text=True)
    data = json.loads(example.stdout)
    path = tmp_path / "input.json"
    path.write_text(example.stdout, encoding="utf-8-sig")
    result = subprocess.run(command+["--input",str(path)],check=True,capture_output=True,text=True)
    assert not result.stderr
    report = json.loads(result.stdout)
    assert report["evidence"] == "SYNTHETIC_OFFLINE_ONLY_NO_EMPIRICAL_PERFORMANCE"
    assert report["broker_orders"] == 0 and report["folds"][0]["status"] == "CLOSED"
    data["schema"] = "broker_history"
    path.write_text(json.dumps(data))
    invalid = subprocess.run(command+["--input",str(path)],capture_output=True,text=True)
    assert invalid.returncode == 2 and "synthetic scenario schema required" in invalid.stderr
