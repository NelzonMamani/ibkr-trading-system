from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest import TestCase

from src.strategies.ross_momentum.observation_reports import exit_review
from src.strategies.ross_momentum.observation_stream import ClosedTradeStream
from pathlib import Path
from runpy import run_path

replay = run_path(str(Path(__file__).resolve().parents[1] / "tools/ross/replay_mdc_evidence.py"))
bar_units = replay["bar_units"]
bid_warning = replay["bid_warning"]
event_samples = replay["event_samples"]
replay_books = replay["replay_books"]
tick_intervals = replay["tick_intervals"]
volume_point = replay["volume_point"]

OPEN = datetime(2026, 12, 22, 14, 30, tzinfo=timezone.utc)
BASE = int(OPEN.timestamp())


def iso(offset):
    return (OPEN + timedelta(seconds=offset)).isoformat()


def receipt(kind):
    daily = kind == "daily"
    return dict(kind=kind, bar_size="1 day" if daily else "1 min", symbol="ABC", con_id=1,
                what="TRADES", state="COMPLETE", format_date=1 if daily else 2,
                use_rth=int(daily), requested_utc=iso(61), ended_utc=iso(63), items=[])


class SessionVolume(TestCase):
    def setUp(self):
        self.d, self.m = receipt("daily"), receipt("minute")
        for i in range(35):
            day = OPEN - timedelta(days=i)
            if day.weekday() < 5:
                self.d["items"].append(dict(date=day.strftime("%Y%m%d"), volume="100.25",
                                            received_utc=iso(62)))
        self.m["items"] = [dict(date=str(BASE+i), volume="501", received_utc=iso(62))
                           for i in (-60, 0, 60)]

    def point(self):
        return volume_point(self.d, self.m, "20261221")

    def test_excludes_extended_and_unclosed(self):
        p = self.point()
        self.assertEqual((p["closed_minutes"], p["rth_volume"], p["adv20"]), (1, "501", "100.25"))
        self.assertFalse(p["at_least_5x"])
        self.assertFalse(p["tick8_verified"])
        self.assertFalse(p["execution_allowed"])

    def test_lower_daily_total_is_visible_without_changing_denominator(self):
        self.assertTrue(self.point()["daily_below_closed"])
        self.d["items"][0]["volume"] = "501"
        self.assertFalse(self.point()["daily_below_closed"])
        self.assertEqual(self.point()["adv20"], "100.25")

    def test_gap_duplicate_and_late(self):
        prior = self.m["items"].pop(1)
        self.assertIsNone(self.point())
        self.m["items"].extend([prior, prior])
        self.assertIsNone(self.point())
        self.m["items"].pop()
        prior["received_utc"] = iso(65)
        self.assertIsNone(self.point())

    def test_missing_baseline_or_wrong_scope(self):
        self.m["con_id"] = 2
        self.assertIsNone(self.point())
        self.m["con_id"] = 1
        self.d["items"] = self.d["items"][:20]
        self.assertIsNone(self.point())

    def test_half_coverage_and_scale(self):
        bars = [dict(kind="TRADES_5S", con_id=1, symbol="ABC", start=BASE+i, request_id=2,
                     received_utc=iso(i+6), connection_epoch=3, volume=1) for i in range(0, 60, 5)]
        self.m["items"][1]["volume"] = "12"
        def check():
            return bar_units(bars, [self.m], 3)["ABC/1"]
        self.assertEqual(check()["equal"], 1)
        bars.append(bars[-1])
        self.assertEqual(check()["equal"], 1)
        bars.append(dict(bars[-1], volume=3))
        self.assertEqual(check()["unusable"], 1)
        del bars[-3:]
        self.assertEqual(check()["unusable"], 1)

    def test_tick_difference_separate_streams_and_stale_clocks(self):
        self.m.update(requested_utc=iso(123), ended_utc=iso(127))
        for item in self.m["items"]:
            item["received_utc"] = iso(124)
        def tick(s, value):
            return datetime.fromisoformat(iso(s)), Decimal(value)
        ticks = {("ABC", 1, 3): [tick(59, 400)], ("ABC", 1, 4): [tick(119, 901)]}
        self.assertEqual(tick_intervals(ticks, [self.m]), [])
        ticks["ABC", 1, 3].append(tick(117, 901))
        self.assertEqual(tick_intervals(ticks, [self.m]), [])
        ticks["ABC", 1, 3].append(tick(119, 901))
        point, = tick_intervals(ticks, [self.m])
        self.assertEqual(point["raw_per_historical"], "1")
        self.assertFalse(point["tick8_verified"])

    def test_directional_pulse_from_closed_pairs(self):
        stream = ClosedTradeStream("ABC", 1, 2, 3)
        for i in range(0, 60, 5):
            row = stream.push(2, 3, BASE+i, 5, 6, 4, 6 if i < 50 else 4,
                              1 if i < 50 else 4, iso(i+6))
        self.assertEqual(row["volume_pulse"]["ratio"], 4)
        self.assertTrue(row["volume_pulse"]["red_above_peak_green"])
        self.assertFalse(row["volume_pulse"]["execution_allowed"])
        stream.push(2, 3, BASE+70, 5, 6, 4, 5, 1, iso(76))
        self.assertIsNone(stream.push(2, 3, BASE+75, 5, 6, 4, 5, 1, iso(81))["volume_pulse"])


class DecisionEvidence(TestCase):
    def test_atomic_print_timing_isolated_from_selection(self):
        from src.strategies.ross_momentum.observation_pulse import decode_print
        at = datetime.fromisoformat(iso(1.3))
        value = decode_print(f"1;10;{(BASE+1)*1000};200;1;true", at)[0]
        update = (at, 88, "ABC", 1, iso(-5), "rt_volume", value, True)

        def run(updates, **changes):
            rows = [(datetime.fromisoformat(iso(2)), [dict(self.q, **changes)]),
                    (datetime.fromisoformat(iso(10)), [])]
            samples = replay["timed_samples"](rows, updates)
            return replay_books([self.review], samples, 3, timing=True)["test"]

        self.assertEqual(run([update])["handoff"]["volume_source"], "RTVOLUME")
        self.assertEqual(run([update], raw_volume_received_utc=iso(1))["handoff"]["volume_source"], "TICK8")
        self.assertNotIn("handoff", self.run_book())
        for index, replacement in enumerate((datetime.fromisoformat(iso(3)), 89, "XYZ", 2,
                                             iso(-4), "rt_rejected", "{}", False)):
            altered = list(update)
            altered[index] = replacement
            self.assertNotIn("handoff", run([altered]))
        self.assertNotIn("handoff", run([update, update]))
        for fields in (dict(last="1.01"), dict(bid_received_utc=iso(-1)),
                       dict(ask_received_utc=iso(-1)), dict(bid=.89), dict(last_received_utc=iso(.5))):
            self.assertNotIn("handoff", run([update], **fields))
        self.review["finished_utc"] = iso(1.4)
        self.assertNotIn("handoff", run([update], bid_received_utc=iso(1.6), ask_received_utc=iso(1.6)))

    def setUp(self):
        self.review = dict(kind="CHART_REVIEW", symbol="ABC", con_id=1, request_id=2,
                           connection_epoch=3, bar_close_utc=iso(0), finished_utc=iso(.1),
                           risk_off=[], execution_allowed=False, triggers=[
                               dict(event_id="test", bar_close_utc=iso(0), trigger_cents=100, stop_cents=90)])
        self.q = dict(symbol="ABC", con_id=1, stream_id=88, connection_epoch=3, state="LIVE",
                      market_data_type=1, market_data_type_received_utc=iso(-2), requested_utc=iso(-5),
                      time_utc=iso(2), last_trade_epoch=BASE+1, last_trade_epoch_received_utc=iso(1),
                      last=1, last_received_utc=iso(1), raw_volume=100, raw_volume_received_utc=iso(.8),
                      bid=1, ask=1.02, bid_received_utc=iso(1), ask_received_utc=iso(1))

    def run_book(self):
        return replay_books([self.review], [(datetime.fromisoformat(iso(2)), [self.q]),
                                            (datetime.fromisoformat(iso(10)), [])], 3)["test"]

    def test_receipt_diagnostics_do_not_join_two_stale_books(self):
        samples = [(datetime.fromisoformat(iso(2)), [
            dict(self.q, bid_received_utc=iso(-1)),
            dict(self.q, ask_received_utc=iso(-1)),
            dict(self.q, connection_epoch=4),
            dict(self.q, feed_conflict=True)]),
            (datetime.fromisoformat(iso(10)), [dict(self.q, time_utc=iso(10))])]
        result = replay_books([self.review], samples, 3)["test"]
        clocks = result["receipt_clocks"]
        self.assertEqual((clocks["samples"], clocks["paired"], clocks["synchronized"]), (2, 0, 0))
        self.assertEqual(clocks["ask"]["fresh"], 1)
        self.assertEqual(clocks["bid"]["stale"], 1)
        self.assertEqual(result["state"], "NO_FRESH_BOOK")

    def test_receipt_ages_do_not_certify_prices(self):
        self.q.update(bid_received_utc=iso(0), raw_volume_received_utc=iso(3))
        stats = self.run_book()["receipt_clocks"]
        self.assertEqual(stats["paired"], 1)
        self.assertEqual(stats["synchronized"], 0)
        self.assertEqual(stats["raw_volume"]["invalid"], 1)
        self.assertEqual(stats["bid"]["min_age_s"], 2)

    def test_csv_false_is_clean_but_unknown_flags_block(self):
        self.q["raw_volume_received_utc"] = iso(1.2)
        for flag, clean in (("", True), ("False", True), ("True", False), ("?", False)):
            self.q = replay["archive_snapshot"](dict(self.q, feed_conflict=flag), 3)
            self.assertEqual(self.run_book()["state"] == "FRESH_BOOK_STUDY", clean)

    def test_retirement_before_or_at_quote_wins_even_out_of_order(self):
        self.q["raw_volume_received_utc"] = iso(1.2)
        samples = [(datetime.fromisoformat(iso(2)), [self.q])]
        for kind in ("CANCEL", "IB_ERROR"):
            for t in (0, 1, 2, 3):
                end = dict(self.review, kind=kind, received_utc=iso(t))
                result = replay_books([end, self.review], samples, 3)["test"]
                if t <= 2:
                    self.assertEqual(result["terminal_reason"], "STREAM_LOST")
                    self.assertNotIn("first_price_ready", result)
                else:
                    self.assertEqual(result["state"], "FRESH_BOOK_STUDY")
            self.assertEqual(replay_books([self.review, end], [], 3)["test"]["terminal_reason"], "STREAM_LOST")
            other = dict(end, request_id=5, received_utc=iso(1))
            self.assertEqual(replay_books([self.review, other], samples, 3)["test"]["state"], "FRESH_BOOK_STUDY")
            with self.assertRaises(ValueError):
                replay_books([self.review, dict(end, con_id=88)], samples, 3)

    def test_activity_uses_only_received_same_stream_intervals(self):
        book = dict(frozen_utc=iso(7))
        def activity(*rows):
            return replay["recent_activity"](rows, self.review, book)
        row = dict(self.review, kind="TRADES_5S", start=BASE, received_utc=iso(6),
                   volume="0", ohlc=["1"]*4)
        self.assertEqual(activity(row, row)["interval_volume"], 0)
        self.assertEqual(activity(row, dict(row, volume="2"))["status"], "CONFLICT")
        for change in (dict(request_id=22), dict(connection_epoch=12), dict(con_id=2),
                       dict(start=BASE-10), dict(received_utc=iso(7.1)), dict(start=BASE+5)):
            self.assertEqual(activity(dict(row, **change))["status"], "NO_RECENT_BAR")

    def test_valid_book_requires_volume(self):
        r = self.run_book()
        self.assertEqual(r["checks"], {"UNALIGNED_RAW_VOLUME": 1})
        self.assertEqual(r["block"], "PRICE_READY_SAMPLE_INCOMPLETE")
        self.assertEqual(r["first_price_ready"]["ask_cents"], 102)
        clocks = r["first_price_ready"]["sample_clocks"]
        self.assertEqual(clocks["raw_volume_minus_trade_second_ms"], -200)
        self.assertEqual(clocks["raw_volume_age_ms"], 1200)
        self.assertEqual(r["state"], "NO_FRESH_BOOK")
        self.q["raw_volume_received_utc"] = iso(1.2)
        self.assertEqual(self.run_book()["state"], "FRESH_BOOK_STUDY")

    def test_stale_ask_and_predecision_bid(self):
        self.q["ask_received_utc"] = iso(-1)
        self.assertIn("OUTDATED_OR_FUTURE_ASK", self.run_book()["checks"])
        self.q.update(ask_received_utc=iso(1), bid_received_utc=iso(0))
        self.assertIn("OUTSIDE_DECISION_OR_CONNECTION", self.run_book()["checks"])

    def test_callback_isolation_and_time_order(self):
        base = [(datetime.fromisoformat(iso(2)), [self.q])]
        def change(i, price, stream=88):
            return (datetime.fromisoformat(iso(i)), stream, "ABC", 1, iso(-5), "bid", price, True)
        changes = [change(1, 9), change(3, 5, 22), change(4, 2), change(5, 4), change(5, 6)]
        observed = [row["bid"] for _, batch in event_samples(base, changes) for row in batch]
        self.assertEqual(observed, [2])
        self.assertEqual(self.q["bid"], 1)

    def test_stop_veto_wins(self):
        self.q["bid"] = .89
        self.assertEqual(self.run_book()["state"], "STOP_ALREADY_BREACHED")

    def test_exit_uses_only_armed_trail(self):
        t = dict(entry_utc=iso(0), exit_utc=iso(5), stop_cents=90,
                 stop_events=[dict(kind="TRAIL_RAISED", stop_cents=105, utc=iso(2))])
        updates = [(datetime.fromisoformat(iso(i)), Decimal(101)) for i in (1, 2, 3, 6)]
        self.assertEqual(bid_warning(t, updates)["at"], iso(3))
        self.assertIsNone(bid_warning(t, updates[:2]+updates[-1:]))

    def test_realised_loss_and_open_state(self):
        row = dict(state="FLAT", ask_cents=991, stop_cents=982, bid_cents=851, gross_cents=-140)
        self.assertEqual(exit_review(row), (9, -140/9, 131, "LOSS_BEYOND_1R"))
        self.assertIsNone(exit_review(dict(row, state="OPEN_NO_OBSERVED_EXIT"))[1])
        self.assertEqual(exit_review(dict(row, state="ENTRY_BLOCKED"))[-1], "ENTRY_BLOCKED")


class OpenBidStudy(TestCase):
    def test_coverage_stops_at_capture_and_never_assumes_exit(self):
        study = replay["open_bid_coverage"]
        trade = dict(entry_utc=iso(0))
        def events(*times):
            return [(datetime.fromisoformat(iso(t)), 100) for t in times]
        self.assertEqual(study(trade, 5, events(120), iso(119)), "WINDOW_BEFORE_DEADLINE")
        self.assertEqual(study(trade, 5, events(0, 151), iso(150)), "NO_POSITION_BID")
        self.assertEqual(study(trade, 5, events(119), iso(150)), "ONLY_EARLY_BIDS")
        self.assertEqual(study(trade, 5, events(120), iso(150)), "BID_AT_OR_AFTER_DEADLINE")
        self.assertEqual(study(trade, None, events(120), iso(150)), "UNKNOWN_ENTRY_STREAM")
        self.assertIsNone(study(dict(trade, exit_utc=iso(2)), 5, events(2), iso(150)))
        self.assertNotIn("exit_utc", trade)


class TickCohorts(TestCase):
    def test_clock_and_benchmark_separation(self):
        def row(symbol, cid, seconds, raw):
            return dict(symbol=symbol, con_id=cid, start=BASE+seconds,
                        raw_delta=raw, historical=10, raw_per_historical=str(raw/10))
        groups = replay["tick_cohorts"]([row("SPY", 1, 60, 12), row("QQQ", 2, 60, 14),
                                        row("XYZ", 3, 60, 10), row("XYZ", 3, -60, 0)])
        self.assertEqual(len(groups), 3)
        benchmark, = [g for g in groups if g["group"] == "SPY_QQQ"]
        self.assertEqual(benchmark["median_raw_per_historical"], "1.3")
        self.assertEqual(benchmark["contracts"], 2)
        self.assertEqual(sum(g["exact"] for g in groups), 1)
        self.assertFalse(any(g["tick8_verified"] or g["execution_allowed"] for g in groups))
