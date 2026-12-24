from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import json
import pytest
from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.three_engine_replay import Plan, ActiveTrading, Selection
from src.strategies.ross_momentum.protective_bid import ProtectiveBid

T = datetime(2026, 12, 22, 22, tzinfo=timezone.utc)


def at(n):
    return T + timedelta(seconds=n)


def arm(account=None, symbol="DFSC", cid=944739656, ask=874, stop=866):
    stock = CandidateIdentity(symbol, con_id=cid, currency="USD")
    ts = int(T.timestamp())
    plan = Plan(stock, "manual", frozenset(), ts, ts + 10, ask, stop, ask, 1, family="MANUAL")
    a = account or ActiveTrading(Selection(), 100000, lambda *_: 1)
    a.frame_epoch = ts
    key = a.buy_and_manage(plan, ts, ask)
    assert key and a.fill(key, stock, "entry-" + symbol, 1, ask)
    assert a.reconcile(key, stock, 1, 0, 1, verified=True)
    return ProtectiveBid(a, key, entered=T, epoch=45, stream=100004, requested=at(-4), live_since=at(-3))


def tick(s=1, **updates):
    r = dict(
        symbol="DFSC",
        con_id="944739656",
        sequence="1",
        stream_id="100004",
        connection_epoch="45",
        requested_utc=at(-4).isoformat(),
        received_utc=at(s).isoformat(),
        market_data_type="1",
        feed_conflict="",
        broker_error="",
        field="bid",
        value="8.61",
    )
    return dict(r, **updates)


@pytest.mark.parametrize(
    "sym,cid,ask,stop,price,delay",
    [
        ("DFSC", 944739656, 874, 866, "8.61", 15.36356),
        ("VBIO", 949785966, 223, 221, "2.18", 88.306406),
        ("VBIO", 949785966, 224, 222, "2.22", 46.356712),
        ("VBIO", 949785966, 220, 218, "2.16", 31.083606),
    ],
)
def test_unaccompanied_bid(sym, cid, ask, stop, price, delay):
    w = arm(None, sym, cid, ask, stop)
    r = w.on_callback(tick(delay, symbol=sym, con_id=cid, value=price), now=at(delay))
    assert r["phase"] == "DRAIN" and not r["fill_inferred"] and not r["execution_allowed"]
    assert r["owned"] == r["covered"] == 1 and r["decision_utc"] == r["received_utc"]
    assert len(w.trade.fills) == 1 and not w.trade.closed


@pytest.mark.parametrize(
    "change",
    [
        dict(value="NaN"),
        dict(value="0"),
        dict(value="-1"),
        dict(value="Infinity"),
        dict(value="8.67"),
        dict(field="ask"),
        dict(field="bid_size"),
        dict(field="last"),
        dict(field="raw_volume"),
        dict(symbol="VBIO"),
        dict(con_id=3),
        dict(stream_id=5),
        dict(connection_epoch=44),
        dict(requested_utc=at(-1).isoformat()),
        dict(market_data_type="3"),
        dict(broker_error="2103"),
        dict(feed_conflict="True"),
        dict(sequence=True),
    ],
)
def test_reject(change):
    w = arm()
    assert w.on_callback(tick(**change), now=at(1)) is None and not w.trade.exiting


def test_race():
    w = arm()
    with ThreadPoolExecutor(4) as pool:
        calls = list(pool.map(lambda n: w.on_callback(tick(sequence=n), now=at(1)), range(1, 21)))
    assert sum(bool(x) for x in calls) == 1
    assert w.account.stop_fill(w.key, w.stock, "protective", 1, 861)
    assert w.trade.owned == 0 and not w.on_callback(tick(2, sequence=22), now=at(2))


def test_concurrent():
    w = arm()
    other = arm(w.account, "VBIO", 949785966, 223, 221)
    assert w.on_callback(tick(), now=at(1))
    assert not other.trade.exiting and other.trade.covered == 1
    assert other.on_callback(tick(symbol="VBIO", con_id=949785966, value="2.19"), now=at(1))


def test_retirement():
    for update in [
        dict(market_data_type="0"),
        dict(broker_error="2103"),
        dict(stream_id=100005, requested_utc=T.isoformat()),
    ]:
        w = arm()
        assert not w.on_callback(tick(**update), now=at(1)) and w.retired
        assert not w.on_callback(tick(2, sequence=3), now=at(2))
    w = arm()
    w.account.disconnected = True
    assert not w.on_callback(tick(), now=at(1)) and w.retired


def test_stop_priority_and_clocks():
    w = arm()
    assert not w.on_callback(tick(0), now=T)
    assert not w.on_callback(tick(2), now=at(1))
    assert not w.on_callback(tick(1), now=at(3.01))
    assert w.raise_stop(870, at(4)) and not w.raise_stop(868, at(5))
    assert not w.on_callback(tick(3, sequence=2), now=at(4))
    assert w.on_callback(tick(5, sequence=3, value="8.70"), now=at(5))


def test_paired_clock():
    for second, valid in [(0, False), (2, True)]:
        w = arm()
        sample = dict(
            second=int(at(second).timestamp()),
            stream=100004,
            epoch=45,
            id=2000002,
            symbol="DFSC",
            con_id=944739656,
            sent=at(-3).isoformat(),
            received=at(2).isoformat(),
            bid="8.61",
            ask="8.74",
            bid_size=100,
            ask_size=400,
        )
        assert (
            bool(w.on_callback(tick(2, field="paired_book", value=json.dumps(sample)), now=at(2)))
            == valid
        )


def test_no_valid_bid_differs_from_above_stop():
    w = arm()
    assert not w.on_callback(tick(field="last"), now=at(1))
    assert w.observed_bids == 0
    assert not w.on_callback(tick(2, sequence=2, value="8.71"), now=at(2))
    assert w.observed_bids == 1
    assert not w.on_callback(tick(3, sequence=2, value="8.60"), now=at(3))
    assert w.observed_bids == 1


def test_replacement_at_same_timestamp_fences_old_stream():
    watch = arm()
    assert not watch.on_callback(tick(value="8.75"), now=at(1))
    assert not watch.on_callback(tick(sequence="2", stream_id=100005,
                                      requested_utc=at(.5).isoformat()), now=at(1))
    assert watch.retired
    assert watch.retirement_reason == "STREAM_REPLACED"
    assert not watch.on_callback(tick(2, sequence="3"), now=at(2))


def test_stop_comparison_distinguishes_early_warning_from_a_better_bid():
    from src.strategies.ross_momentum.protective_bid import sampled_stop_comparison
    signal = dict(stop_cents=244, bid_cents="243.00", received_utc=at(1).isoformat())
    event = dict(kind="SAMPLED_STOP", utc=at(30).isoformat(), stop_cents=244, bid_cents=244)
    sample = dict(stop_events=[event], exit_utc=event["utc"], exit_reason=event["kind"])
    result = sampled_stop_comparison(sample, signal)
    assert result["lead_seconds"] == 29 and result["callback_minus_sampled_cents"] == "-1.00"
    assert not result["fill_inferred"] and not result["execution_allowed"]
    for change in (dict(stop_events=[]), dict(stop_events=[event, event]),
                   dict(exit_utc=None), dict(stop_events=[dict(event, stop_cents=245)])):
        assert sampled_stop_comparison(dict(sample, **change), signal) is None


def test_sim_rebind_preserves_trail_and_requires_later_bid():
    w = arm()
    assert w.raise_stop(870, at(.1))
    new = dict(stream_id=100005, requested_utc=at(.5).isoformat())
    live = tick(**new, field="market_data_type", value="1", sequence=3)
    assert w.on_callback(live, now=at(1)) is None
    successor = w.resume_sim_stream(live, now=at(1))
    assert successor.stop == 870 and successor.ask_receipt is None
    assert not w.resume_sim_stream(live, now=at(1))
    assert not successor.on_callback(tick(1, **new, sequence=4), now=at(1))
    assert not successor.on_callback(tick(2, sequence=5), now=at(2))
    bid = tick(2, **new, sequence=6, value="8.69")
    signal = successor.on_callback(bid, now=at(2))
    assert signal["stop_cents"] == 870 and signal["covered"] == 1 and not signal["fill_inferred"]
    assert successor.on_callback(bid, now=at(2)) is None


@pytest.mark.parametrize("change", [dict(connection_epoch=46), dict(field="bid"),
    dict(value="3"), dict(market_data_type="2"), dict(broker_error="354"), dict(feed_conflict="True")])
def test_sim_rebind_rejects_uncertain_streams(change):
    w = arm()
    live = dict(tick(stream_id=100005, requested_utc=at(.5).isoformat(),
                     field="market_data_type", value="1"), **change)
    w.on_callback(live, now=at(1))
    assert w.retired and not w.resume_sim_stream(live, now=at(1))


@pytest.mark.parametrize("difference,expected", [
    ("25.0", "HIGHER_BID"), ("0", "SAME_BID"), ("-2", "LOWER_BID")])
def test_sampled_price_does_not_prove_callback_execution(difference, expected):
    from src.strategies.ross_momentum.protective_bid import protection_audit
    row = dict(valid_bid_callbacks=2, _last_valid_bid=at(3).isoformat(), _max_bid_gap=1.5,
               stop_comparison=dict(callback_minus_sampled_cents=difference),
               protective_signal=dict(received_utc=at(3).isoformat(),
                                      recovery_state="AWAITING_VERIFIED_RECEIPT"))
    anchor = dict(entry_utc=T.isoformat(), state="FLAT", exit_utc=at(86).isoformat())
    result = protection_audit(row, anchor, dict(quote_events_dropped=0))
    assert result["continuous"] and result["max_bid_silence_s"] == 1.5
    assert not result["ledger_backed_continuity"]
    assert result["comparison"] == expected and result["receipt_pending"]
    assert not result["fill_inferred"] and not result["execution_allowed"]


def test_open_sample_with_and_without_callback_warning():
    from src.strategies.ross_momentum.protective_bid import protection_audit
    meta = dict(capture_end_utc=at(36).isoformat(), quote_events_dropped=0)
    entry = dict(entry_utc=T.isoformat(), state="OPEN_NO_OBSERVED_EXIT")
    row = dict(valid_bid_callbacks=1, _last_valid_bid=at(1).isoformat(), _max_bid_gap=1)
    open_review = protection_audit(row.copy(), entry, meta)
    assert open_review["max_bid_silence_s"] == 35 and not open_review["continuous"]
    assert open_review["comparison"] == "UNRESOLVED"
    row["protective_signal"] = dict(received_utc=at(1).isoformat(),
                                    recovery_state="AWAITING_VERIFIED_RECEIPT")
    for changes in (dict(sim_rebindings=[{}]), dict(reconciliation={"issue":"stream"})):
        warning = protection_audit(dict(row, **changes), entry, meta)
        assert warning["comparison"] == "NO_SAMPLED_EXIT" and warning["receipt_pending"]
        assert not warning["continuous"] and not warning["fill_inferred"]


def test_independent_clock_cannot_suppress_stop_or_invent_fill():
    w = arm()
    assert w.supervision(T)["state"] == "AWAITING_FIRST_BID"
    assert not w.on_callback(tick(1, value="8.70"), now=at(1))
    assert w.supervision(at(3))["state"] == "MONITORING"
    assert not w.on_callback(tick(4, sequence=2, field="ask", value="8.71"), now=at(4))
    assert w.supervision(at(4))["state"] == "BID_SILENCE"
    assert not w.trade.exiting and w.trade.covered == 1
    assert w.on_callback(tick(5, sequence=3), now=at(5))
    state = w.supervision(at(90))
    assert state["receipt_pending"] and not state["fill_inferred"]
    assert state["state"] == "AWAITING_VERIFIED_RECEIPT"
    assert not w.on_callback(tick(91, sequence=4), now=at(91))
    assert w.trade.exit_attempt == 0
    with pytest.raises(ValueError):
        w.supervision(at(2))


def test_replacement_does_not_inherit_price_freshness():
    w = arm()
    assert not w.on_callback(tick(1, value="8.70"), now=at(1))
    row = tick(2, sequence=2, stream_id=100005, requested_utc=at(1.5).isoformat(),
               field="market_data_type", value="1")
    assert w.on_callback(row, now=at(2)) is None
    new = w.resume_sim_stream(row, now=at(2))
    assert w.supervision(at(2))["state"] == "RETIRED"
    assert new.supervision(at(2))["state"] == "AWAITING_FIRST_BID"
    assert new.supervision(at(5))["state"] == "BID_SILENCE"
    assert new.on_callback(tick(6, sequence=3, stream_id=100005,
                                requested_utc=at(1.5).isoformat()), now=at(6))


@pytest.mark.parametrize("kind", ["PROMOTE_RT", "RT_FALLBACK", "ERROR_CANCEL", "LEFT_GROUP"])
def test_cancellation_without_successor_blocks_continuity(kind):
    from src.strategies.ross_momentum.protective_bid import protection_audit
    entry = dict(entry_utc=T.isoformat(), state="FLAT", exit_utc=at(1).isoformat())
    event = dict(action=kind, con_id=42, symbol="XYZ", stream_id=22, utc=at(.5).isoformat())
    origin = dict(event, action="CARRIED_IN", utc=at(-1).isoformat())
    ledger = dict(epoch=1, dropped=0, events=[origin, event])
    meta = dict(quote_events_dropped=0, connection_epoch=1, collector_release="7.6.1", stream_audit=ledger)

    def check():
        return protection_audit(dict(valid_bid_callbacks=2, symbol="XYZ", con_id=42,
                                     initial_stream_id=22, _last_valid_bid=at(.4).isoformat()), entry, meta)

    assert check()["stream_coverage"] == kind and not check()["continuous"]
    event["utc"] = at(1.1).isoformat()
    assert check()["continuous"] and check()["ledger_backed_continuity"]
    for data, key, bad in [(ledger, "dropped", False), (ledger, "epoch", True),
                           (meta, "quote_events_dropped", False)]:
        prior = data[key]
        data[key] = bad
        assert not check()["ledger_backed_continuity"]
        data[key] = prior
    ledger["events"] = []
    assert not check()["continuous"]
    ledger["events"] = [origin, event]
    ledger["dropped"] = 1
    assert not check()["continuous"]
    del meta["stream_audit"]
    assert not check()["continuous"]


def test_timeout_bid_evidence_does_not_reprice_or_cross_streams():
    from src.strategies.ross_momentum.protective_bid import _timeout_bid, _timeout_windows
    key = ("USAX", 42)
    anchor = dict(exit_reason="TEST_TIMEOUT", timeout_due_utc=T.isoformat(),
                  exit_utc=at(34.987).isoformat(), exit_id=200)
    paths = {key: [(at(34.987), 1698, 1701,
                    dict(request_id=200, stream_id=55, requested_utc=at(-10).isoformat()))]}
    row = dict(symbol="USAX", con_id=42)
    window = _timeout_windows([row], {key:anchor}, paths, dict(connection_epoch=3, quote_events_dropped=0))[key]
    tick = dict(field="bid", value="17.04", stream_id="55", connection_epoch="3",
                requested_utc=at(-10).isoformat(), received_utc=at(.444157).isoformat(),
                market_data_type="1", broker_error="", feed_conflict="")
    for change in [dict(stream_id=54), dict(connection_epoch=2), dict(feed_conflict="True"),
                   dict(received_utc=at(-.01).isoformat()), dict(received_utc=at(35).isoformat()),
                   dict(requested_utc=at(-20).isoformat()), dict(value="NaN"), dict(field="bid_size")]:
        _timeout_bid(dict(tick, **change), window)
    _timeout_bid(tick, window)
    report = row["timeout_bid_review"]
    assert report["bid_callbacks"] == 1 and report["first_bid_after_due_s"] == .444157
    assert report["sampled_delay_s"] == 34.987 and not report["fill_inferred"]


@pytest.mark.parametrize("field,value", [("frozen", True), ("grant", 2), ("covered", 0),
                                          ("exit_phase", "REVIEW"), ("fills", {})])
def test_uncertain_trade_cannot_change_callback_stop(field, value):
    w = arm()
    if field == "grant":
        w.trade.cancelled = False
    setattr(w.trade, field, value)
    assert not w.raise_stop(870, at(1))
    assert w.stop == 866 and w.watermark == T
