import json
from datetime import datetime, timedelta, timezone

import pytest

from src.core.ross_paper_journal import supervised_recording, current_journal
from tools.ross.paper_experiments import publish, review

START = datetime(2026, 12, 23, 15, tzinfo=timezone.utc)


def stamp(s):
    return (START + timedelta(seconds=s)).isoformat()


def journal(tmp_path, symbols=("AAA",), mutate=lambda x: None):
    rows = []

    def record(kind, t, **data):
        rows.append(dict(run="one", mode="PAPER", received=stamp(t), event=kind, data=data))

    record("START", 0, schema=1)
    record("SELECTION", .1, cycle="cycle1", evaluated=list(symbols), watchlist=list(symbols))
    for symbol in symbols:
        record("SIGNAL", .2, cycle="cycle1", symbol=symbol, setup_family_id="ABCD",
               trigger_id="cross", trigger_ready=True, stop_loss_price=9.95)
    for s, bid in enumerate((999, 1005, 1010, 1015, 1008), 1):
        for field, kind, value, offset in (("market_timestamp", 45, stamp(s), .01),
                                           ("ask", 2, (bid+1)/100, .02),
                                           ("bid", 1, bid/100, .03)):
            for i, symbol in enumerate(symbols, 1):
                record("QUOTE_FIELD", s+offset, epoch=1, request=i, con_id=i+40, symbol=symbol,
                       tick_type=kind, field=field, value=value, feed=1, confirmed=True,
                       feed_at=stamp(0), received_at=stamp(s+offset))
    record("END", 6, incomplete=False)
    mutate(rows)
    path = tmp_path / "test.jsonl"
    path.write_text("".join(json.dumps(row)+"\n" for row in rows))
    return path


def test_interleaved_signal_experiments(tmp_path):
    path = journal(tmp_path, ("AAA", "BBB", "CCC", "DDD", "EEE"))
    report = json.loads(publish(path).read_text())
    assert report["execution_allowed"] is False
    assert report["matched_stock_signals"] == report["distinct_matched_stocks"] == 5
    assert report["mean_matched_delta_r_vs_2r"]["FIXED_3R"] == 1
    for i, row in enumerate(report["decisions"], 1):
        assert row["con_id"] == i+40
        assert len(row["policies"]) == 5
        assert all(p["initial_risk_cents"] == 5 and not p["execution_allowed"]
                   for p in row["policies"].values())
        assert row["policies"]["TRAIL_1R"]["exit_reason"] == "TRAILING_STOP"
    with pytest.raises(FileExistsError):
        publish(path)


@pytest.mark.parametrize("mutation,expected", [
    (lambda r: r.insert(3, r[2]), "DUPLICATE_SIGNAL"),
    (lambda r: r[2]["data"].update(entry_price=9.99), "ASK_ABOVE_ENTRY"),
    (lambda r: r[1]["data"].update(evaluated=[]), "UNBOUND_SIGNAL"),
    (lambda r: r[2]["data"].update(trigger_ready=False), "NOT_READY"),
    (lambda r: r[2]["data"].update(stop_loss_price=None), "NO_STRUCTURAL_STOP"),
    (lambda r: r[3]["data"].update(tick_type=88), "NO_FRESH_BOOK"),
    (lambda r: r[3]["data"].update(feed=3), "NO_FRESH_BOOK"),
    (lambda r: r[3]["data"].update(received_at=stamp(3)), "NO_FRESH_BOOK"),
    (lambda r: [x["data"].update(request=8) for x in r[3:-1] if x["data"]["field"] == "bid"], "NO_FRESH_BOOK"),
    (lambda r: r.__delitem__(slice(6,9)), "GAPPED"),
    (lambda r: r.__delitem__(slice(9,-1)), "INCOMPLETE")
])
def test_exclusions(tmp_path, mutation, expected):
    result = review(journal(tmp_path, mutate=mutation))
    assert result["states"].get(expected) == 1, result["states"]
    assert result["matched_stock_signals"] == int(expected == "DUPLICATE_SIGNAL")


@pytest.mark.parametrize("mutation", [lambda r: r.pop(), lambda r: r[-1]["data"].update(incomplete=True),
                                     lambda r: r[3].update(mode="LIVE"), lambda r: r[2].update(run="other")])
def test_bad_journal(tmp_path, mutation):
    with pytest.raises(ValueError):
        review(journal(tmp_path, mutate=mutation))


def test_operator_owns_writer_even_on_exception(tmp_path):
    assert current_journal.get() is None
    with pytest.raises(RuntimeError, match="construction failed"):
        with supervised_recording(tmp_path) as log:
            assert current_journal.get() is log
            raise RuntimeError("construction failed")
    assert current_journal.get() is None
    assert log.closed and not log.worker.is_alive()
    with pytest.raises(ValueError):
        review(log.path)
    with supervised_recording(tmp_path) as clean:
        clean.record("SELECTION", cycle="a", evaluated=[])
    assert not clean.worker.is_alive()
    assert review(clean.path)["selection_cycles"] == 1


def test_real_price_callbacks_to_private_report(tmp_path, monkeypatch):
    from threading import Event, RLock
    from types import SimpleNamespace as NS
    from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
    from src.core import ross_paper_journal
    from src.ibkr import market_data_client

    class Clock(datetime):
        second_offset = 0

        @classmethod
        def now(cls, tz=None):
            return START + timedelta(seconds=cls.second_offset)

    monkeypatch.setattr(ross_paper_journal, "datetime", Clock)
    monkeypatch.setattr(market_data_client, "datetime", Clock)
    with supervised_recording(tmp_path) as log:
        ticker = NS(contract=NS(symbol="ABC", conId=41), rossFocus=True, marketDataType=1,
                    marketDataTypeConfirmed=True, marketDataTypeReceivedAt=START, requestStartedAt=START)
        client = NS(_lock=RLock(), _market_update_event=Event(), _market_data={8: {}},
                    _quote_callback_ticker=lambda *a, **k: ticker, _freeze_first_complete=lambda _: None,
                    _position_connection_epoch=3, _ross_paper_journal=log)
        log.record("FOCUS_OPENED", symbol="ABC", con_id=41, epoch=3, request=8)
        log.record("SELECTION", cycle="one", evaluated=["ABC"], manual=["ABC"], watchlist=["ABC"],
                   contracts={"ABC": 41}, streams={"ABC":dict(con_id=41, epoch=3, request=8)})
        log.record("SIGNAL", cycle="one", symbol="ABC", setup_family_id="ABCD", trigger_ready=True,
                   entry_price=10, stop_loss_price=9.95)
        for s, bid in enumerate((999, 1005, 1010, 1015, 1008), 1):
            Clock.second_offset = s+.01
            IbkrClient.tickString(client, 8, 45, str(int(START.timestamp())+s))
            Clock.second_offset = s+.02
            IbkrClient.tickPrice(client, 8, 2, (bid+1)/100, None)
            Clock.second_offset = s+.03
            IbkrClient.tickPrice(client, 8, 1, bid/100, None)
    report = json.loads(publish(log.path).read_text())
    stream, = report["coverage"]
    assert stream["bid_count"] == 5 and stream["max_bid_gap_s"] == 1
    row, = report["decisions"]
    assert row["continuous"] is True
    assert row["quote_timing"]["state"] == "FIELDS_SEEN"
    assert report["touch_entries"] == 1
    assert report["first_touch"]["10"]["3"] == {"TARGET":1}
    assert row["first_touch"]["horizons"]["10"]["3"]["seconds"] == 3
    assert row["focus_source"] == "MANUAL"
    assert row["state"] == "MATCHED"
    assert row["policies"]["FIXED_3R"]["gross_r"] == 3
