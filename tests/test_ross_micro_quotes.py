from collections import Counter, defaultdict
from datetime import timedelta
import pytest

from test_ross_impulse_features import bar, now, T
from tools.ross.micro_quotes import segments, projections, score, excursion
from src.strategies.ross_momentum.impulse_features import resistance_context
from src.strategies.ross_momentum.impulse_exits import simulate, path


def stamp(ms):
    return T + timedelta(milliseconds=ms)


def event(ms, value, field="bid", stream=3):
    return dict(symbol="X", con_id="1", connection_epoch="2", stream_id=str(stream),
                sequence=str(ms), requested_utc=T.isoformat(), received_utc=stamp(ms).isoformat(),
                field=field, value=str(value), market_data_type="1", broker_error="", feed_conflict="")


def test_forecast_prefix_and_delayed_score():
    bids = [(stamp(t), price) for t, price in [(10, 99), (60, 100), (110, 101)]]
    assert list(projections(bids)) == [(2, 250, 2), (2, 500, 2)]
    stats = defaultdict(Counter)
    score(bids + [(stamp(360), 102), (stamp(711), 110)], stats)
    assert stats[250]["error_cents"] == 1
    assert not stats[500]["scored"]
    assert not list(projections([(stamp(i), i) for i in (1, 2, 102)]))


@pytest.mark.parametrize("bad", [[event(200, 2), event(200, 3)], [event(200, "NaN")],
                                  [event(200, 2, stream=4)], [event(200, 2, "paired_book")]])
def test_no_bridge(bad):
    before, after = segments([event(100, 1), *bad, event(300, 2)])
    assert before[0] == [(stamp(100), 100)] and before[2] == stamp(200)
    assert after[0] == [(stamp(300), 200)]


def test_ask_to_bid_excursion_and_stop_precedence():
    rows = [event(100, 1), event(200, 1.01, "ask"), event(250, 1.04),
            event(400, .97), event(500, 1.08)]
    bids, quotes, _ = next(segments(rows))
    x = excursion(T, bids, quotes, 98)
    assert x == dict(state="OBSERVED", mfe_cents=3, mae_cents=4, peak_s=.05, trough_s=.2)
    assert excursion(T, bids, quotes, 100)["state"] == "INVALIDATED"
    assert excursion(T, bids[:2], quotes, 98)["state"] == "CENSORED"


def test_later_bid_only_verifies_coverage():
    bids = [(stamp(1000*i), 102) for i in range(1, 11)]
    quotes = [(stamp(100), stamp(50), 100, 101)]
    result = excursion(T, bids + [(stamp(11000), 70)], quotes, 90)
    assert result["mae_cents"] == 1 and result["trough_s"] == 0
    assert excursion(T, bids + [(stamp(12001), 70)], quotes, 90)["state"] == "CENSORED"


def test_closed_frames_and_scope():
    bars = [bar(i, 111, 110) for i in range(60)]
    ctx = resistance_context(bars + [bar(60, 200, 205)], now(61), 109, 10)
    assert set(ctx) == {10, 60, 300} and ctx[300]["high"] == 112
    assert 300 not in resistance_context(bars[1:], now(60), 109, 10)
    assert 300 not in resistance_context(bars[:-1]+[dict(bars[-1], request_id=99)], now(60), 109, 10)
    x = dict(symbol="A", con_id=2, epoch=1, entry=now(60).isoformat(), bars=bars,
             ask=100, spread=1, stop=90,
             bids=[(stamp(301100).isoformat(), 110, None), (stamp(301200).isoformat(), 109, None)])
    assert simulate(x, path(x), "resistance_fade")["reason"] == "resistance_fade"
    x["bids"][-1] = (stamp(301200).isoformat(), 89, None)
    assert simulate(x, path(x), "resistance_fade")["reason"] == "STOP"


def paired(ms, second, rid=4):
    import json
    item = event(ms, 1, "paired_book")
    item["value"] = json.dumps(dict(id=rid, symbol="X", con_id=1, epoch=2, stream=3,
                                    sent=T.isoformat(), received=stamp(ms).isoformat(),
                                    second=int(T.timestamp()) + second, bid="1.01", ask="1.02",
                                    bid_size="50", ask_size="100"))
    return item


def test_paired_book_isolated_clocks_and_deadlines():
    rows = [paired(500, 0), paired(1400, 1), paired(1500, 1, 5)]
    bids, quotes, boundary = next(segments(rows, paired=True, signal=stamp(100)))
    assert bids == [(stamp(1400), 101)]
    assert boundary == stamp(1500)
    assert excursion(stamp(100), bids, quotes, 90)["state"] == "NO_FRESH_BOOK"
    assert excursion(stamp(100), bids, quotes, 90, deadline=2)["state"] == "CENSORED"
    assert next(segments(rows))[0] == []


def test_paired_rejects_errors_clock_regression_and_conflicts():
    for other in (paired(1600, 0), dict(paired(1600, 1), broker_error="error"),
                  dict(paired(1600, 1), feed_conflict="True"), event(1600, 1)):
        bids, _, boundary = next(segments([paired(1400, 1), other], paired=True))
        assert boundary == stamp(1600) and len(bids) == 1


def test_damping_requires_same_direction_and_stable_spread():
    from tools.ross.micro_quotes import damped
    bids = [(stamp(10), 99), (stamp(60), 100), (stamp(110), 101)]
    books = {t: (t, t, p, p+1) for t, p in bids}
    assert damped(bids, 2, 2, books) == .5
    books[stamp(110)] = (stamp(110), stamp(110), 101, 103)
    assert damped(bids, 2, 2, books) is None
    assert damped(bids, 2, 2, {}) is None


def test_green_exhaustion_is_causal_and_needs_all_three_frames():
    bars = [bar(i, 100, 100) for i in range(116)]
    bars.extend([bar(116, 110, 113), bar(117, 113, 116),
                 bar(118, 116, 117, 30), bar(119, 117, 118, 30)])
    x = dict(symbol="A", con_id=2, epoch=1, entry=now(120).isoformat(), bars=bars,
             ask=110, spread=1, stop=100,
             bids=[(stamp(601100).isoformat(), 116, None), (stamp(601200).isoformat(), 118, None)])
    h = path(x)
    assert simulate(x, h, "extended_fade")["reason"] == "extended_fade"
    assert not h[-1]["signals"]["resistance_fade"]
    x["bars"] = bars[-60:]
    assert path(x)[-1]["signals"]["effort_fade"]
    assert not path(x)[-1]["signals"]["extended_fade"]
    x["bars"] = bars[:-1] + [dict(bars[-1], received_utc=stamp(603000).isoformat())]
    assert not path(x)[-1]["signals"]["effort_fade"]
