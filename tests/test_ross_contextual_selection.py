from copy import deepcopy
from dataclasses import replace
from datetime import datetime, date, timedelta, timezone
import json

import pytest

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.patterns.pattern_inputs import IndicatorSet, LevelSet, LiquidityContext, PatternInputs
from src.strategies.ross_momentum.policy.contextual_selection import compare, emit_snapshot, replay

ROW = dict(symbol="TEST", last_price=2.28, pct_change=75, scanner_rvol=15, volume=1500000,
           expected_phase_volume=100000, float_shares=1500000, catalyst_status="CONFIRMED",
           vwap=2.1, universe_rank=1, bid=2.27, ask=2.28, prev_close=1.15)
NEWS = dict(acquisition_health="healthy")
NOW = datetime(2026, 12, 14, 14, 12, tzinfo=timezone.utc)
PRIOR = dict(symbol="TEST", date=date(2026, 12, 11), high=1.74, close=1.15, gain_pct=137,
             verified=True, event_at=datetime(2026, 12, 11, 13, 30, tzinfo=timezone.utc))


def snapshot():
    bars = [Candle(2.16, 2.19, 2.1, 2.18, 110, NOW-timedelta(minutes=3)),
            Candle(2.18, 2.20, 2.15, 2.17, 80, NOW-timedelta(minutes=2)),
            Candle(2.20, 2.29, 2.19, 2.28, 300, NOW-timedelta(minutes=1))]
    return PatternInputs("TEST", "1m", bars, None, LevelSet(resistance_levels=(2.65,)),
                         IndicatorSet(ema9=2.2, ema20=2.1), LiquidityContext(.01),
                         timeframe_candles={"1m": bars}, observed_at_utc=NOW)


@pytest.mark.parametrize("name,key,value", [
    ("price", "last_price", 20.01), ("gain", "pct_change", 9.99),
    ("float", "float_shares", 20000001), ("rvol", "scanner_rvol", 4.99),
    ("catalyst", "catalyst_status", "ABSENT")])
def test_one_exception(name, key, value):
    row = dict(ROW, **{key: value})
    if name == "price":
        row.update(bid=20, ask=20.01)
    result = replay(row, NEWS, snapshot(), as_of=NOW, prior=PRIOR, round_trip_cost=.01)
    assert result["failed"] == [name] and result["decision"] == "CONTEXT_WATCH"
    assert result["chart"]["prior_event"]
    assert result["shadow_focus"] == (name != "price")


@pytest.mark.parametrize("patch", [dict(scanner_rvol=None), dict(last_price=True),
    dict(expected_phase_volume=8.61), dict(float_shares=19024), dict(pct_change=float("nan")),
    dict(data_quality_flags=["VOLUME_UNIT_UNVERIFIED"]), dict(price_status="STALE"),
    dict(catalyst_status="DATA_UNAVAILABLE"), dict(pct_change_synthetic=True)])
def test_bad_data(patch):
    result = compare(dict(ROW, **patch), NEWS)
    assert result["decision"] == "RECOVER_DATA" and not result["shadow_focus"]


def test_pre_and_veto():
    row = dict(ROW, expected_phase_volume=354, catalyst_status="DATA_UNAVAILABLE", float_shares=19024)
    assert compare(row, NEWS)["missing"] == ["rvol", "float", "catalyst"]
    assert compare(ROW, dict(NEWS, dilution_flag=True))["decision"] == "BLOCKED"
    assert compare(dict(ROW, halted=True), NEWS)["decision"] == "BLOCKED"
    assert compare(ROW, dict(acquisition_health="degraded"))["decision"] == "RECOVER_DATA"
    assert compare(dict(ROW, scanner_rvol=4, pct_change=9), NEWS)["decision"] == "REJECT"
    assert compare(dict(ROW, scanner_rvol=5, pct_change=10, float_shares=20000000,
                        last_price=1), NEWS)["decision"] == "STRICT_WATCH"


def test_trace_never_promotes_a_different_contract(capsys):
    rows = [dict(ROW, con_id=13, last_price=2.15), dict(ROW, con_id=14, last_price=2.30)]
    for watch in (rows, list(reversed(rows))):
        emit_snapshot(rows, watch, [rows[1]], {"TEST": NEWS}, mode="READ_ONLY",
                      policy="ROSS_MOMENTUM", strategy="ross_momentum", mock=False)
        traces = [json.loads(line.split(" ", 1)[1]) for line in capsys.readouterr().out.splitlines()]
        assert [x["focused"] for x in traces] == [False, True]
        assert [x["con_id"] for x in traces] == [13, 14]
        assert [x["pillars"]["price"]["value"] for x in traces] == [2.15, 2.30]
        assert all(x["pillars"]["catalyst"]["status"] == "UNKNOWN" for x in traces)


@pytest.mark.parametrize("bad", [True, "13", 0, -1, None])
def test_trace_rejects_unbound_focus(bad, capsys):
    row = dict(ROW, con_id=13)
    emit_snapshot([row], [row], [dict(row, con_id=bad)], {"TEST": NEWS}, mode="READ_ONLY",
                  policy="ROSS_MOMENTUM", strategy="ross_momentum", mock=False)
    result = json.loads(capsys.readouterr().out.split(" ", 1)[1])
    assert result["watched"] and not result["focused"]


def test_replay_guards():
    row = dict(ROW, catalyst_status="ABSENT")
    for prior in (None, dict(PRIOR, symbol="OTHER"), dict(PRIOR, date=date(2026, 12, 10))):
        assert replay(row, NEWS, snapshot(), prior=prior, as_of=NOW)["decision"] == "NEEDS_CONTEXT"
    assert not replay(row, NEWS, snapshot(), prior=PRIOR, as_of=NOW, round_trip_cost=.10)["shadow_focus"]
    bars = snapshot()
    bars.candles.append(Candle(2, 3, 1, 3, 1000, NOW))
    assert replay(row, NEWS, bars, prior=PRIOR, as_of=NOW)["chart"] is None


@pytest.mark.parametrize("mode,policy,mock", [("LIVE", "ROSS_MOMENTUM", False),
    ("PAPER", "ROSS_MOMENTUM", False), ("READ_ONLY", "OTHER", False),
    ("READ_ONLY", "ROSS_MOMENTUM", True), ("READ_ONLY", "ROSS_MOMENTUM", False)])
def test_trace_only(mode, policy, mock, capsys):
    row = deepcopy(ROW)
    emit_snapshot([row], [row], [], {"TEST": NEWS}, mode=mode, policy=policy,
                  mock=mock, strategy="ross_momentum")
    trace = capsys.readouterr().out
    assert row == ROW
    if mode == "READ_ONLY" and policy == "ROSS_MOMENTUM" and not mock:
        result = json.loads(trace.split(" ", 1)[1])
        assert result["watched"] and not result["focused"] and not result["shadow_focus"]
    else:
        assert not trace


@pytest.mark.parametrize("patch", [dict(pct_change=-2), dict(scanner_rvol=.2),
                                   dict(float_shares=150000000), dict(last_price=80)])
def test_extreme_deviation_is_not_marginal(patch):
    assert compare(dict(ROW, **patch), NEWS)["decision"] == "REJECT"


def test_summary_separates_historical_data_and_current_trace():
    from scripts.certification.ross_shadow_summary import summarize
    old = "[ROSS][FOCUS][EVAL] symbol=TEST price=2.28 pct_change=75 float=1500000 catalyst_status=DATA_UNAVAILABLE"
    current = "[ROSS][SHADOW_V1] " + json.dumps(compare(ROW, NEWS))
    assert summarize([old])["decisions"] == {"RECOVER_DATA": 1}
    assert summarize([old, current])["decisions"] == {"STRICT_WATCH": 1}
    assert summarize([])["source"] == "NO_ROWS"


@pytest.mark.parametrize("patch,extra,cost,expected", [
    ({}, {}, .01, True),
    ({"scanner_rvol": None}, {}, .01, False),
    ({"scanner_rvol": 4.99}, {}, .01, False),
    ({"float_shares": None}, {}, .01, False),
    ({"universe_rank": 4}, {}, .01, False),
    ({"vwap": 2.3}, {}, .01, False),
    ({"ask": 2.4}, {}, .01, False),
    ({"halted": True}, {}, .01, False),
    ({"ssr": True}, {}, .01, False),
    ({}, {"adverse": True}, .01, False),
    ({}, {"dilution_flag": True}, .01, False),
    ({}, {"news_diagnostic_status": "stale_news"}, .01, False),
    ({}, {}, None, False),
    ({}, {}, .15, False),
])
def test_unresolved_catalyst_review_is_replay_only(patch, extra, cost, expected):
    row = {**ROW, "catalyst_status": "DATA_UNAVAILABLE", **patch}
    news = {"acquisition_health": "degraded", **extra}
    result = replay(row, news, snapshot(), as_of=NOW, round_trip_cost=cost)
    assert result["technical_review"] is expected
    assert result["shadow_focus"] is False
    assert result["decision"] in ("RECOVER_DATA", "BLOCKED")
    assert result["pillars"]["catalyst"]["status"] == "UNAVAILABLE"
    assert compare(row, news)["technical_review"] is False


def _review_snapshot(*, bars=None, ema9=2.2, ema20=2.1, resistance=2.65, five=None):
    base = snapshot()
    one_minute = list(bars if bars is not None else base.timeframe_candles["1m"])
    frames = {"1m": one_minute}
    if five is not None:
        frames["5m"] = five
    return PatternInputs(
        "TEST", "1m", one_minute, None,
        LevelSet(resistance_levels=(resistance,)),
        IndicatorSet(ema9=ema9, ema20=ema20),
        LiquidityContext(.01),
        timeframe_candles=frames,
        observed_at_utc=NOW,
    )


@pytest.mark.parametrize("flags", [[], ["VOLUME_UNIT_UNVERIFIED"]])
def test_tiny_rvol_baseline_cannot_be_hidden_by_other_volume_failure(flags):
    row = dict(
        ROW,
        catalyst_status="DATA_UNAVAILABLE",
        expected_phase_volume=999,
        data_quality_flags=flags,
    )
    result = replay(
        row, {"acquisition_health": "degraded"}, snapshot(),
        as_of=NOW, round_trip_cost=.01,
    )
    assert "rvol" in result["missing"]
    assert result["pillars"]["rvol"]["baseline_review"] is True
    assert result["technical_review"] is False


@pytest.mark.parametrize("status", ["ABSENT", "INVALID"])
def test_explicit_catalyst_failure_or_invalidity_never_enters_technical_review(status):
    result = replay(
        dict(ROW, catalyst_status=status), NEWS, snapshot(),
        as_of=NOW, round_trip_cost=.01,
    )
    assert result["technical_review"] is False
    assert result["pillars"]["catalyst"]["status"] in ("FAIL", "INVALID")


def test_incomplete_or_malformed_completed_bars_cannot_enter_technical_review():
    base_bars = snapshot().timeframe_candles["1m"]
    incomplete = _review_snapshot(bars=base_bars[:2])
    malformed_bars = list(base_bars)
    malformed_bars[-1] = Candle(2.20, 2.21, 2.19, 2.22, 300, NOW-timedelta(minutes=1))
    malformed = _review_snapshot(bars=malformed_bars)
    row = dict(ROW, catalyst_status="DATA_UNAVAILABLE")
    news = {"acquisition_health": "degraded"}
    for inputs in (incomplete, malformed):
        result = replay(row, news, inputs, as_of=NOW, round_trip_cost=.01)
        assert result["technical_review"] is False
        assert result["chart"] is None


@pytest.mark.parametrize("prerequisite", [
    "ema_order", "higher_lows", "completed_breakout", "buying_volume_expansion",
])
def test_each_chart_prerequisite_is_independently_required(prerequisite):
    base_bars = list(snapshot().timeframe_candles["1m"])
    ema9, ema20 = 2.2, 2.1
    if prerequisite == "ema_order":
        ema9, ema20 = 2.0, 2.1
    elif prerequisite == "higher_lows":
        base_bars[0] = Candle(2.16, 2.19, 2.16, 2.18, 110, NOW-timedelta(minutes=3))
    elif prerequisite == "completed_breakout":
        base_bars[-1] = Candle(2.18, 2.29, 2.17, 2.19, 300, NOW-timedelta(minutes=1))
    elif prerequisite == "buying_volume_expansion":
        base_bars[-1] = Candle(2.20, 2.29, 2.19, 2.28, 100, NOW-timedelta(minutes=1))
    result = replay(
        dict(ROW, catalyst_status="DATA_UNAVAILABLE"),
        {"acquisition_health": "degraded"},
        _review_snapshot(bars=base_bars, ema9=ema9, ema20=ema20),
        as_of=NOW,
        round_trip_cost=.01,
    )
    assert result["technical_review"] is False


def test_down_five_minute_structure_vetoes_technical_review():
    end = NOW.replace(minute=NOW.minute - NOW.minute % 5, second=0, microsecond=0)
    five = [
        Candle(2.30, 2.40, 2.20, 2.30, 500, end-timedelta(minutes=15)),
        Candle(2.20, 2.30, 2.10, 2.20, 450, end-timedelta(minutes=10)),
        Candle(2.10, 2.20, 2.00, 2.10, 400, end-timedelta(minutes=5)),
    ]
    result = replay(
        dict(ROW, catalyst_status="DATA_UNAVAILABLE"),
        {"acquisition_health": "degraded"},
        _review_snapshot(five=five),
        as_of=NOW,
        round_trip_cost=.01,
    )
    assert result["chart"]["trend_5m"] == "DOWN"
    assert result["technical_review"] is False


@pytest.mark.parametrize("resistance,expected", [(2.57, True), (2.569, False)])
def test_two_r_room_boundary_uses_completed_pullback_low_and_costs(resistance, expected):
    result = replay(
        dict(ROW, catalyst_status="DATA_UNAVAILABLE"),
        {"acquisition_health": "degraded"},
        _review_snapshot(resistance=resistance),
        as_of=NOW,
        round_trip_cost=.01,
    )
    assert result["chart"]["room_after_costs"] is expected
    assert result["technical_review"] is expected


@pytest.mark.parametrize("holiday", [False, True])
def test_one_miss_research_and_forward_marks(monkeypatch, holiday):
    from ross_rvol_test_support import strict_rvol_receipts
    from src.market_data import session_pct_change
    original = session_pct_change.get_config
    holidays = {date(2026, 11, 26)}
    if holiday:
        holidays.add(date(2026, 12, 11))
    monkeypatch.setattr(session_pct_change, "get_config",
                        lambda key: holidays if key == "MARKET_HOLIDAYS" else original(key))
    from src.ibkr.sdk_profile import OFFICIAL_SDK_VERSION
    from src.market_data.session_pct_change import compute_phase_aware_rvol
    from src.strategies.ross_momentum.policy.contextual_selection import research_cohort, five_minute_mark

    dates = [(NOW - timedelta(days=i)).date() for i in range(1, 36)]
    dates = [d for d in dates if d.weekday() < 5 and d not in holidays][:20]

    def receipts(day, shares):
        tick, basis = strict_rvol_receipts(
            symbol="TEST", con_id=13, shares=shares, average=400000, request_id=5,
            observed_at=datetime.combine(day, NOW.timetz()), sdk_distribution=OFFICIAL_SDK_VERSION)
        tick["scanner_session"] = "PRE"
        return tick, basis

    def check(volume=2000000, baseline=360000, cost=.01, completed=NOW, receipt_dates=dates, news=NEWS, inputs=None, **changes):
        phase = compute_phase_aware_rvol(session_label="PRE", session_volume=volume, avg_volume_20d=400000)
        tick, basis = receipts(NOW.date(), volume)
        basis["completed_at_utc"] = completed
        basis["selected_dates"] = tuple(d.isoformat() for d in reversed(receipt_dates))
        row = dict(ROW, evidence_class="SYNTHETIC", mode="SIM", reference_trading_date=dates[0].isoformat(), reference_is_previous_completed_session=True,
                   pct_change=98.26, session="PRE", volume=volume, volume_evidence=tick,
                   float_source="fixture", float_asof=NOW, con_id=13, quote_request_id=5,
                   quote_timestamp_utc=NOW, quote_received_at_utc=NOW, avg_volume_20d=400000,
                   average_daily_volume_window_days=20, scanner_rvol=phase.rvol_phase,
                   expected_phase_volume=phase.expected_phase_volume,
                   adv20_volume_basis=basis)
        row.update(changes)
        return research_cohort(row, news, inputs or snapshot(), as_of=NOW, round_trip_cost=cost,
                               history=[receipts(d, baseline)[0] for d in receipt_dates], prior_dates=receipt_dates)

    # The scanner rounds both sides of the cutoff to the same display value.
    assert check(prev_close=2.0728, pct_change=10.0) is None
    assert check(prev_close=2.0727, pct_change=10.0)["group"] == "STRICT"
    assert check(prev_close=2.07, last_price=2.277, pct_change=10.0)["group"] == "STRICT"
    assert check(prev_close=2.0728, pct_change=10.0, catalyst_status="UNKNOWN") is None
    assert check(prev_close=2.0728, pct_change=10.0, volume=1800000) is None
    assert check(prev_close=2.0728, pct_change=10.0, volume=21000000, float_shares=21000000) is None
    assert check(pct_change=75) is None
    for invalid in (None, True, 0, -1, float("nan"), float("inf")):
        assert check(prev_close=invalid) is None
    for stale in (None, "2026-12-11" if holiday else "2026-12-10", "2026-12-12", "2026-12-13", "2026-12-14"):
        assert check(reference_trading_date=stale) is None
    assert check(reference_is_previous_completed_session=False) is None
    for seconds in (1, 300):
        assert check(completed=NOW + timedelta(seconds=seconds)) is None
    assert check(completed=None) is None
    assert check(completed=NOW.replace(tzinfo=None)) is None
    assert check(completed=NOW - timedelta(seconds=1))["group"] == "STRICT"
    assert check(reference_trading_date=dates[0].strftime("%Y%m%d"))["group"] == "STRICT"
    assert check(reference_trading_date=dates[1].strftime("%Y%m%d")) is None
    for status, group in (("CONFIRMED", "STRICT"), ("DATA_UNAVAILABLE", "UNKNOWN_CATALYST")):
        for bad in (None, "invalid", NOW.replace(tzinfo=None), NOW + timedelta(microseconds=1),
                    NOW + timedelta(minutes=5)):
            assert check(catalyst_status=status, news_asof=bad) is None
            assert check(catalyst_status=status, news_asof=NOW, news=dict(NEWS, news_asof=bad)) is None
        for valid in (NOW - timedelta(seconds=1), NOW.isoformat(), NOW.astimezone(timezone(timedelta(hours=-5)))):
            assert check(catalyst_status=status, news_asof=valid)["group"] == group
    strict = check()
    assert strict["group"] == "STRICT" and not strict["execution_allowed"]
    matching_chart = replace(snapshot(), candidate_identity=CandidateIdentity("TEST", con_id=13))
    other_contract = replace(snapshot(), candidate_identity=CandidateIdentity("TEST", con_id=14))
    other_symbol = replace(
        snapshot(), symbol="OTHER",
        candidate_identity=CandidateIdentity("OTHER", con_id=13),
    )
    assert check(inputs=matching_chart)["group"] == "STRICT"
    assert check(inputs=other_contract) is None
    assert check(inputs=other_symbol) is None
    for invalid_con_id in (None, True, 0, -1, "13"):
        invalid_chart = replace(
            snapshot(), candidate_identity=CandidateIdentity("TEST", con_id=invalid_con_id),
        )
        assert check(inputs=invalid_chart) is None
        assert check(inputs=matching_chart, con_id=invalid_con_id) is None
    natural = dict(evidence_class="NATURAL_READ_ONLY", mode="READ_ONLY", news_asof=NOW)
    assert check(inputs=matching_chart, **natural)["group"] == "STRICT"
    assert check(inputs=other_contract, **natural) is None
    assert check(**natural) is None
    # Both histories agree, but a genuine interior session is missing.
    for substitute in (date(2026, 11, 26), date(2026, 11, 28), date(2026, 11, 10)):
        wrong = sorted(dates[:5] + dates[6:] + [substitute], reverse=True)
        assert check(receipt_dates=wrong) is None
        assert check(1800000, receipt_dates=wrong) is None
    assert check(1800000)["group"] == "MATCHED_CLOCK"
    assert check(1800000, 360001) is None and check(1799999) is None
    assert check(1800000, 10) is None and check(1800000, quote_request_id=9) is None
    assert check(21000000, float_shares=21000000)["group"] == "FLOAT_TURNOVER"
    assert check(20999999, float_shares=21000000) is None
    assert check(23000000, float_shares=23000000) is None
    assert check(average_daily_volume_window_days=2) is None
    assert check(1800000, catalyst_status="UNKNOWN") is None
    assert check(catalyst_status="DATA_UNAVAILABLE")["group"] == "UNKNOWN_CATALYST"
    assert check(catalyst_status="ABSENT") is None
    assert check(cost=.20) is None and check(halted=True) is None
    assert check(quote_timestamp_utc=NOW-timedelta(seconds=3)) is None
    quote = dict(con_id=13, symbol="TEST", evidence_class="SYNTHETIC", mode="SIM",
                 quote_received_at_utc=NOW+timedelta(minutes=5), quote_timestamp_utc=NOW+timedelta(minutes=5),
                 market_data_status="LIVE", bid=2.35, ask=2.36, halted=False)
    assert five_minute_mark(strict, quote) == pytest.approx(.06)
    target = quote["quote_timestamp_utc"]
    for bad in (None, "invalid", target.replace(tzinfo=None), target-timedelta(microseconds=1),
                target+timedelta(seconds=2, microseconds=1)):
        assert five_minute_mark(strict, dict(quote, quote_received_at_utc=bad)) is None
    assert five_minute_mark(strict, dict(quote, quote_received_at_utc=target+timedelta(seconds=2))) == pytest.approx(.06)
    assert five_minute_mark(strict, dict(quote, snapshot_timeout=True)) is None
    assert five_minute_mark(strict, dict(quote, price_status="STALE")) is None
    assert check(evidence_class=None) is None and check(mode="LIVE") is None
    assert five_minute_mark(strict, dict(quote, bid=2.29)) == 0
    assert five_minute_mark(strict, dict(quote, bid=2.20)) == pytest.approx(-.09)
    for patch in (dict(con_id=14), dict(quote_timestamp_utc=NOW), dict(halted=True), dict(bid=3)):
        assert five_minute_mark(strict, dict(quote, **patch)) is None

    from src.strategies.ross_momentum.policy.contextual_selection import summarize_research_marks
    mixed = [(strict, quote)]
    for label, mode in (("NATURAL_READ_ONLY", "READ_ONLY"), ("SUPERVISED_PAPER", "PAPER"), ("LIVE", "LIVE")):
        assert check(evidence_class=label, mode=mode) is None
        screen = check(evidence_class=label, mode=mode, news_asof=NOW, inputs=matching_chart)
        assert screen["mode"] == mode and screen["execution_allowed"] is False
        mark = dict(quote, evidence_class=label, mode=mode, bid=2.20)
        assert five_minute_mark(strict, mark) is None
        mixed.append((screen, mark))
    separated = summarize_research_marks(mixed)["by_evidence"]
    assert len(separated) == 4
    for screen, _ in mixed:
        result = separated[screen["evidence_class"]]["by_session"]["PRE"]["STRICT"]
        assert result["screens"] == result["measured"] == 1
        assert result["positive"] == int(screen is strict)
    later = dict(strict, at=NOW + timedelta(seconds=1))
    later_quote = dict(quote, quote_received_at_utc=target+timedelta(seconds=1), quote_timestamp_utc=later["at"] + timedelta(minutes=5))
    other = dict(strict, con_id=14)
    batch = [(later, later_quote), (strict, None), (other, dict(quote, con_id=14))]
    for items in (batch, reversed(batch)):
        report = summarize_research_marks(items)
        control = report["by_evidence"]["SYNTHETIC"]["by_session"]["PRE"]["STRICT"]
        assert (control["screens"], control["measured"], control["missing"]) == (2, 1, 1)
        assert control["mean_net_usd_per_share"] == pytest.approx(.06)
    assert summarize_research_marks([(strict, None), (strict, quote)])["by_evidence"]["SYNTHETIC"]["conflicting_first_screens"] == 1
    assert summarize_research_marks([(strict, None)])["by_evidence"]["SYNTHETIC"]["by_session"]["PRE"]["STRICT"]["mean_net_usd_per_share"] is None


@pytest.mark.parametrize("market_ms,delay_ms,accepted", [
    (0, 0, True), (0, 250, True), (59900, 250, True),
    (0, -250, False), (0, 60000, False), (60000, 0, False),
])
def test_matched_clock_uses_market_minute_and_receipt_freshness(market_ms, delay_ms, accepted):
    from ross_rvol_test_support import strict_rvol_receipts
    from src.market_data.market_metrics_context import matched_clock_rvol

    def tick(at, shares):
        item, _ = strict_rvol_receipts(symbol="TEST", con_id=13, shares=shares,
                                       average=400000, request_id=5, observed_at=at)
        item["scanner_session"] = "PRE"
        return item

    previous = [NOW - timedelta(days=i) for i in range(1, 36)]
    previous = [t for t in previous if t.weekday() < 5 and t.date() != date(2026, 11, 26)][:20]
    history = [tick(t, 360000) for t in previous]
    market = previous[0] + timedelta(milliseconds=market_ms)
    history[0].update(market_timestamp_utc=market.isoformat(),
                      received_at_utc=(market + timedelta(milliseconds=delay_ms)).isoformat())
    ratio = matched_clock_rvol(tick(NOW, 1800000), history, prior_dates=[t.date() for t in previous])
    assert ratio == (5.0 if accepted else None)
