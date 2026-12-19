"""Offline callback and SIM tests. No socket, broker dispatch or account data."""
from datetime import datetime, timezone
from threading import Event, RLock
from types import SimpleNamespace as NS

import pytest

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.three_engine_replay import (
    ActiveTrading, Plan, RossSimFrame, RossSimSession, Selection, SetupMonitor, Snapshot,
    first_complete_quote,
)

NOW = int(datetime(2026, 12, 18, 14, 40, tzinfo=timezone.utc).timestamp())
X = CandidateIdentity("XYZ", con_id=42, currency="USD")


def stamp(n):
    return datetime.fromtimestamp(n, timezone.utc)


def history_for(family, volume=1500):
    def history(stock, frames):
        impulse = [(3., 3.08, 2.98, 3.05), (3.05, 3.2, 3.05, 3.19), (3.19, 3.30, 3.18, 3.29)]
        flag = [(3.29, 3.30, 3.28, 3.29)] * 5
        if family == "FIRST_PULLBACK":
            flag = [(3.29, 3.30, 3.24, 3.26), (3.27, 3.28, 3.25, 3.26)]
        if family == "CONSOLIDATION_BREAKOUT":
            impulse = []
        raw = impulse + flag + [(3.29, 3.32, 3.29, 3.31)]
        raw = [(3., 3.05, 2.98, 3.02)] * (31 - len(raw)) + raw
        bars = {name: [Candle(*v, volume if i == 1 else 1000, stamp(NOW - i * seconds))
                       for i, v in zip(range(31, 0, -1), raw)]
                for name, seconds in (("1m", 60), ("10s", 10), ("5m", 300))}
        return stock, "RTH_OPEN", stamp(NOW), bars
    return history


@pytest.mark.parametrize("family", ["FIRST_PULLBACK", "BULL_FLAG", "CONSOLIDATION_BREAKOUT", "FLAT_TOP_BREAKOUT"])
def test_registry_to_risk_once(monkeypatch, family):
    from src.strategies.ross_momentum.three_engine_replay import ReplayQuote
    from src.risk import risk_engine as risk
    from src.strategies.ross_momentum import ross_momentum_risk_overlay as overlay

    # Control the fixture policy, leaving the actual decision services intact.
    settings = dict(RUN_MODE_EFFECTIVE="SIM", RISK_MAX_POSITION_SIZE=1,
                    RISK_MAX_OPEN_POSITIONS=5, RISK_MAX_TOTAL_EXPOSURE_PCT=15,
                    LIFECYCLE_MANUAL_KILL_SWITCH=False, RISK_STRATEGY_LIMITS={},
                    ROSS_RISK_MIN_GAP=10, ROSS_RISK_MAX_GAP=100,
                    ROSS_RISK_FLOAT_CEILING=20, ROSS_RISK_RVOL_FLOOR=5,
                    ROSS_RISK_CONFIDENCE_FLOOR=0.5, ROSS_RISK_COOLDOWN_TICKS=2,
                    ROSS_RISK_MAX_ATTEMPTS_PER_SYMBOL=3, DAILY_RISK_MAX_LOSS_AMOUNT=1,
                    DAILY_RISK_GOVERNOR_ENABLED=True, DAILY_RISK_TIMEZONE="America/New_York")
    base = risk.get_config
    monkeypatch.setattr(risk, "get_config", lambda k: settings[k] if k in settings else base(k))
    monkeypatch.setattr(overlay, "get_config", settings.__getitem__)
    monkeypatch.setattr(risk, "get_risk_account_equity", lambda: 10000)
    monkeypatch.setattr(risk, "get_default_capital", lambda: 400)
    monkeypatch.setattr(risk, "get_config_max_position_pct", lambda: .1)
    monkeypatch.setattr(risk, "get_risk_profile_name", lambda: "MICRO")
    monkeypatch.delenv("LIFECYCLE_MANUAL_KILL_SWITCH", raising=False)
    engine = risk.RiskEngine()

    calls = []

    def assess(intent, **kwargs):
        calls.append(intent.setup_family_id)
        return engine.assess_simulated_trade_intent(intent, **kwargs)

    def scan(selection, *args, **kwargs):
        selection.refresh([X])
        selection.risk_facts[X] = (18., 6., 8.)
        return {}

    monkeypatch.setattr(Selection, "scan", scan)
    session = RossSimSession(cash=40000, history=history_for(family),
                             risk=NS(assess_simulated_trade_intent=assess), entry_guard=lambda *a: None)
    session.account.start_trading(X)
    row = dict(bid=3.29, ask=3.31, quote_timestamp_utc=stamp(NOW), quote_timestamp_source="LAST_TRADE")
    quote = ReplayQuote(X, 331, stamp(NOW), stamp(NOW), "LAST_TRADE")
    frame = RossSimFrame(NOW, ((X, row),), None, {X: quote}, {},
                         family_terms={X: (family, NOW + 10, 332, 100)})
    key, = session.advance(frame)
    assert calls == [family]
    assert session.account.trades[key].grant == 1
    assert len(session.observations[X]) > 10
    assert any(result.setup_family_id == family and result.detected for result in session.observations[X])


def test_risk_off_blocks_first_pullback_and_manual_watch_does_not_need_pillars():
    s = Selection()
    s.pin(X.symbol, lambda name: [X])
    monitor = SetupMonitor.from_history(s, history_for("FIRST_PULLBACK", 2200))
    observation = monitor.recognize(X, stamp(NOW))
    assert any(r.detected and "RISK_OFF" in r.risk_flags for r in observation[1])
    assert monitor.confirmed_family(X, observation, ("FIRST_PULLBACK", NOW + 10, 332, 100), NOW) is None


def simulated_entry(symbol, shares):
    stock = CandidateIdentity(symbol, con_id=42, currency="USD")
    a = ActiveTrading(Selection(), 1000000, lambda p, *args: p.size)
    plan = Plan(stock, "direct", frozenset(), NOW, NOW + 20, 260, 250, 270, shares)
    return a, stock, a.buy_and_manage(plan, NOW, 262)


def test_tklf_rejection_no_phantom_trade_or_automatic_split():
    a, stock, key = simulated_entry("TKLF", 2519)
    flat = Snapshot(stock, 0, 0, 0, 250, {})
    assert not a.entry_terminal(key, flat, status="REJECTED", verified=False)
    assert a.available == 1000000 - 2519 * 270
    assert a.entry_terminal(key, flat, status="REJECTED", verified=True)
    assert a.available == 1000000 and a.closed_outcomes(NOW) == ()
    assert a.buy_and_manage(a.trades[key].plan, NOW, 262) is None
    assert len(a.trades) == 1


def test_juns_partial_fill_cancel_exit_and_late_fill():
    a, stock, key = simulated_entry("JUNS", 2400)
    assert a.fill(key, stock, "buy", 1000, 262)
    t = a.trades[key]
    assert t.pending == 1400 and t.frozen
    assert a.exit_and_end(key) == 0
    partial = Snapshot(stock, 1000, 0, 1000, 250, dict(t.fills))
    assert not a.entry_terminal(key, partial, status="REJECTED", verified=True)
    assert a.entry_terminal(key, partial, status="CANCELLED", verified=True)
    assert a.exit_and_end(key) == 1000
    assert not a.fill(key, stock, "buy", 1000, 262)
    assert a.fill(key, stock, "sell", -1000, 314)
    assert a.reconcile(key, stock, 0, 0, 0, verified=True)
    assert a.closed_outcomes(NOW)[0]["net_realized_pnl"] == 520
    assert not a.fill(key, stock, "late", 1, 269) and t.frozen


def test_native_reader_freezes_once_and_rejects_scope_loss(monkeypatch):
    from src.adapters.brokers.ibkr.ibkr_client import IbkrClient

    ib = object.__new__(IbkrClient)
    ib._lock = RLock()
    ib._stop_event = Event()
    ib._market_update_event = Event()
    ib.isConnected = lambda: True
    ib._position_connection_epoch = 9
    ib.client_id = 71
    ib.serverVersion = lambda: 226
    ib.market_data_type = "LIVE"
    ib._requested_market_data_type_code = 1
    ib._quote_trace = NS(callback=lambda *a, **kw: None)
    t = ib._build_ticker(NS(symbol=X.symbol, conId=X.con_id, currency="USD", secType="STK"))
    t.reqId = 17
    ib._ticker_by_req_id = {17: t}
    ib._active_market_req_ids = {17}
    ib._market_data = {17: {}}
    ib._request_type_by_req_id = {17: "MARKET_DATA"}

    def read():
        return ib.first_complete_snapshot(17, client_id=71, connection_epoch=9)

    ib.marketDataType(17, 1)
    ib.tickPrice(17, 1, 3.29, None)
    ib.tickPrice(17, 2, 3.31, None)
    ib.tickPrice(17, 4, 3.30, None)
    ib.tickString(17, 45, str(int(t.requestStartedAt.timestamp())))
    assert read() is None
    ib.tickSize(17, 8, 600)
    receipt = read()
    assert ib.first_complete_snapshot(17, client_id=71, connection_epoch=10) is None
    assert ib.first_complete_snapshot(17, client_id=70, connection_epoch=9) is None
    assert receipt and not t.snapshotEnd
    row = dict(ask=3.31, bid=3.29, last_price=3.30, quote_request_id=17)
    quote, reason = first_complete_quote(X, row, receipt, decision_at=receipt["frozen_utc"])
    assert reason is None and quote.ask == 331
    def scan(selection, *args, **kwargs):
        selection.refresh([X])
        selection.risk_facts[X] = (18., 6., 8.)
        return {}

    monkeypatch.setattr(Selection, "scan", scan)
    row.update(quote_timestamp_source="LAST_TRADE", quote_timestamp_utc=quote.market_timestamp,
               volume_evidence=dict(client_id=71, connection_epoch=9, request_id=17,
                                    raw_value=600, received_at_utc=receipt["raw_volume_received_utc"],
                                    market_timestamp_utc=quote.market_timestamp))
    risk = NS(assess_simulated_trade_intent=lambda *a: pytest.fail("no order expected"))
    session = RossSimSession(cash=40000, history=history_for("FIRST_PULLBACK"), risk=risk,
                             entry_guard=lambda *args: None, native_client=ib)
    clock = datetime.now(timezone.utc)
    session.advance(RossSimFrame(int(clock.timestamp()), ((X, row),), None, {}, {}, decision_at=clock))
    assert session.account.entry_asks == {X: 331}
    assert session.account.native_checks[X]()
    ib.tickPrice(17, 2, 3.39, None)
    assert not session.account.native_checks[X]()
    assert t._first_complete[1] == 3.31 and t.ask == 3.39
    ib.tickPrice(17, 2, 3.31, None)
    assert read() is None  # returning to the same price cannot resurrect the old receipt
    ib._position_connection_epoch += 1
    assert read() is None


def test_cancel_race_requires_updated_execution_and_protection_evidence():
    a, stock, key = simulated_entry("JUNS", 2400)
    assert a.fill(key, stock, "first", 1000, 262)
    t = a.trades[key]
    old = Snapshot(stock, 1000, 0, 1000, 250, dict(t.fills))
    assert a.fill(key, stock, "second", 200, 264)
    assert not a.entry_terminal(key, old, status="CANCELLED", verified=True)
    undercovered = Snapshot(stock, 1200, 0, 1000, 250, dict(t.fills))
    assert not a.entry_terminal(key, undercovered, status="CANCELLED", verified=True)
    assert t.frozen and t.pending == 1200 and a.exit_and_end(key) == 0
    updated = Snapshot(stock, 1200, 0, 1200, 250, dict(t.fills))
    assert a.entry_terminal(key, updated, status="CANCELLED", verified=True)
    assert a.exit_and_end(key) == 1200
    assert a.fill(key, stock, "exit-part", -800, 314)
    assert t.owned == 400 and t.frozen
    assert not a.fill(key, stock, "oversell", -401, 314)
    assert a.exit_and_end(key) == 0
    assert a.fill(key, stock, "exit-rest", -400, 310)
    assert a.reconcile(key, stock, 0, 0, 0, verified=True)
    assert a.closed_outcomes(NOW)[0]["net_realized_pnl"] == 604
