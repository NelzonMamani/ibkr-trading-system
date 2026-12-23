from datetime import datetime, timezone, timedelta
from decimal import Decimal
import pytest
from src.strategies.ross_momentum.market_attention import Attention
from src.strategies.ross_momentum.volume_review import reconcile_minutes
from tools.ross.bridge_check import inspect_project
from tools.ross.policy_statistics import policy_statistics
from tools.ross.trigger_diagnostics import excursion


def test_attention():
    a = Attention()
    for t in range(4):
        for i in range(1, 51):
            if t == 3 and i == 1:
                continue
            a.add(
                dict(
                    rank=str(i),
                    symbol="X" + str(i),
                    con_id=str(i),
                    time_utc=str(t),
                    state="LIVE" if i == 6 and t != 1 else "STALE",
                    broker_error="bad" if t == 2 else "",
                    market_data_type="1",
                    feed_conflict="False",
                )
            )
    r = a.report()
    assert r["alternate_attention_rows"] == {"X6#6": 1}
    assert r["snapshots"]["no_live_focus_with_active_peers"] == 1
    assert r["snapshots"]["no_live_rows"] == 1
    assert r["snapshots"]["feed_uncertain"] == r["snapshots"]["incomplete"] == 1
    assert a.report() == r


def test_volume_join():
    a = dict(symbol="ABC", con_id=11, request_id=22, end=120, previous=2, current=4)
    base = dict(day="2026-12-22", phase="AH", connection_epoch=1)
    s = dict(base, activity=[a, a, dict(a, end=125)])
    h = dict(base, volume=dict(minute_witnesses=[("ABC", 11, 60, "6.0")]))
    assert reconcile_minutes([s, h, h])["counts"] == {"equal_positive": 1}
    assert reconcile_minutes([s, dict(h, phase="RTH")])["counts"] == {"no_history": 1}
    h["volume"]["minute_witnesses"].append(("ABC", 11, 60, "6.01"))
    assert reconcile_minutes([s, h])["counts"] == {"conflict": 1}
    assert reconcile_minutes([s, h])["conflicts"][0]["historical"] == ["6.0", "6.01"]
    h["volume"]["minute_witnesses"].pop(0)
    assert reconcile_minutes([s, h])["comparisons"][0]["difference"] == "-0.01"


def test_excursion():
    t = datetime(2026, 12, 22, tzinfo=timezone.utc)
    book = dict(
        first_price_ready=dict(frozen_utc=t.isoformat(), ask_cents=100),
        observed_path=dict(stop_cents=95),
    )

    def point(s, v):
        return t + timedelta(seconds=s), Decimal(v)

    path = [point(0, 200), point(1, 105), point(1, 105), point(2, 94), point(3, 120)]
    r = excursion(book, path, t + timedelta(seconds=130))
    assert r["state"] == "STOP_SEEN" and r["first_seen_s"] == {"1": 1}
    assert r["minimum_bid_r"] == -1.2
    assert excursion(book, path + [point(1, 102)], t + timedelta(seconds=4))["state"] == "CONFLICT"
    assert excursion(book, path, t + timedelta(seconds=1))["state"] == "TRUNCATED"


def test_policy():
    def sample(i, profit):
        t = datetime(2026, 12, 22, i, tzinfo=timezone.utc).isoformat()
        policy = dict(
            state="FLAT",
            gross_cents=profit,
            initial_risk_cents=5,
            gross_r=profit / 5,
            observed_mfe_r=max(0, profit / 5),
            observed_mae_r=max(0, -profit / 5),
            exit_utc=t,
        )
        return dict(entry_utc=t, state="MATCHED", con_id=1, policies={"A": policy})

    s = dict(
        day="2026-12-22",
        phase="RTH",
        build="a",
        exits=dict(
            lane="E3_DIRECT_SIM",
            comparisons=[sample(2, -5), sample(1, 10), dict(sample(3, 70), state="GAPPED")],
        ),
    )
    r = policy_statistics([s])["results"][0]
    assert r["gross_cents"] == 5 and r["realised_drawdown_cents"] == 5
    assert r["mean_capture"] == 1 and r["capture_samples"] == 1
    assert r["mean_r_after_one_cent_each_side"] == pytest.approx(0.1)
    with pytest.raises(ValueError):
        policy_statistics([s, s])


def test_preflight(tmp_path):
    assert inspect_project("relative")["status"] == "ABSOLUTE_ROOT_REQUIRED"
    assert inspect_project(tmp_path)["checks"]["float"] == "UNREADABLE"
    dest = tmp_path / "src/strategies/ross_momentum"
    dest.mkdir(parents=True)
    (dest / "observer_float_bridge.py").write_text("raise Exception")
    assert inspect_project(tmp_path)["checks"]["float"] == "MISMATCH"


def test_phase_total_precedes_adv_without_leaking_later_history():
    from src.strategies.ross_momentum.volume_review import evidence_at

    base = datetime(2026, 12, 22, 15, tzinfo=timezone.utc)
    key = dict(symbol="A", con_id=1)
    point = dict(
        **key,
        through_utc=base.isoformat(),
        closed_minutes=30,
        phase_volume="301",
        phase_available_utc=(base + timedelta(seconds=2)).isoformat(),
        available_utc=(base + timedelta(seconds=10)).isoformat(),
        adv20="50",
        rvol="6.02",
        at_least_5x=True,
    )
    assert evidence_at([point], key, base) is None
    early = evidence_at([point], key, base + timedelta(seconds=2))
    assert early["phase_volume"] == "301" and early["rvol"] is None
    assert "adv20" not in early and "at_least_5x" not in early
    assert evidence_at([point], key, base + timedelta(seconds=10))["at_least_5x"]
    assert evidence_at([point], dict(key, con_id=2), base + timedelta(seconds=20)) is None


def test_bid_coverage_respects_cutoff_and_counts_terminal_silence():
    from tools.ross.trigger_diagnostics import quote_coverage

    base = datetime(2026, 12, 22, 15, tzinfo=timezone.utc)
    events = [(base + timedelta(seconds=t), 99) for t in (-1, 0, 1, 1, 3, 15)]
    r = quote_coverage(events, base, base + timedelta(seconds=10))
    assert r["callbacks"] == 2 and r["max_gap_s"] == 7
    assert r["gaps_over_threshold"] == 1 and r["silence_beyond_threshold_s"] == 5
    with pytest.raises(ValueError):
        quote_coverage(events, base, base - timedelta(seconds=1))


def test_alias_contract_cannot_inflate_scanner_breadth():
    a = Attention()
    for i in range(1, 51):
        a.add(
            dict(
                rank=str(i),
                symbol="X" + str(i),
                con_id="01" if i == 2 else str(i),
                time_utc="now",
                state="LIVE",
                broker_error="",
                market_data_type="1",
                feed_conflict="False",
            )
        )
    assert a.report()["snapshots"] == {"incomplete": 1}
