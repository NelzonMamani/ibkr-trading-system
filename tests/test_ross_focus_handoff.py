"""All inputs are artificial and exercise only detached one-share SIM."""
from datetime import datetime, timezone
from unittest import TestCase

from src.strategies.ross_momentum.observation_handoff import stream_outcomes
from src.strategies.ross_momentum.observation_stream import ClosedTradeStream


NOW = 1797864000


def iso(t):
    return datetime.fromtimestamp(NOW+t, timezone.utc).isoformat()


class HandoffTest(TestCase):
    def setUp(self):
        self.meta = dict(symbol="XYZ", con_id=42, connection_epoch=71, execution_allowed=False)
        common = dict(self.meta, request_id=800001)
        self.journal = [dict(common, kind="REQUEST", received_utc=iso(-1801))]
        stream = ClosedTradeStream("XYZ", 42, 800001, 71)
        bars = [(3., 3.05, 2.98, 3.02)] * 21
        bars += [(3., 3.08, 2.98, 3.05), (3.05, 3.2, 3.05, 3.19), (3.19, 3.30, 3.18, 3.29)]
        bars += [(3.29, 3.30, 3.28, 3.29)] * 5 + [(3.29, 3.32, 3.29, 3.31)]
        for n in range(360):
            start = n*5 - 1800
            volume = 750 if n >= 348 else 500
            prices = bars[n//12]
            stream.push(800001, 71, NOW+start, *prices, volume, iso(start+5))
            self.journal.append(dict(common, kind="TRADES_5S", start=str(NOW+start),
                                     ohlc=list(map(str, prices)), volume=str(volume), received_utc=iso(start+5)))
        report = stream.review(iso(.1))
        self.event, = [t for t in report["triggers"] if t["family"] == "BULL_FLAG"]
        self.journal.append(dict(common, kind="CHART_REVIEW", triggers=[self.event], risk_off=[],
                                 bar_close_utc=iso(0), decision_utc=iso(.1), finished_utc=iso(.2)))
        self.journal.append(dict(common, kind="FRESH_BOOK_STUDY", event_id=self.event["event_id"],
                                 quote_id=100001, bid_cents=331, ask_cents=332, frozen_utc=iso(1)))
        self.quotes = []
        for i, bid in [(1, 3.31), (2, 3.20)]:
            q = dict(self.meta, connection_start_utc=iso(-2000), request_id=i, stream_id="100001",
                     rank=1, requested_utc=iso(-50), market_data_type=1, market_data_type_received_utc=iso(-49),
                     bid=bid, ask=3.32, last=3.31, last_trade_epoch=NOW+i, frozen_utc=iso(i),
                     last_trade_epoch_received_utc=iso(i), bid_received_utc=iso(i), ask_received_utc=iso(i))
            self.quotes.append(dict(q, direct_quote=q, first_complete=q if i == 1 else None))
        self.context = [dict(self.meta, request_id=55, kind="daily", state="COMPLETE",
                             requested_utc=iso(-2), ended_utc=iso(0),
                             items=[dict(date="20261218", ohlc=[3]*4, received_utc=iso(-1))])]
        self.facts = [dict(self.meta, request_id=1, frozen_utc=iso(1), receipt_ids={"daily":55},
                           review_ready=True, volume_status="TWS_CALIBRATED", float_status="CORROBORATED",
                           catalyst={"status":"ISSUER_EVENT"}, rvol_status="VERIFIED", quote_valid=True,
                           volume=1000000, rvol_20d=6, float_shares=8000000)]

    def run_stream(self):
        return list(stream_outcomes("XYZ", 42, self.journal, self.quotes, self.context, self.facts, "20261218"))

    def test_reconstructed_signal_and_protected_one_share_exit_once(self):
        self.journal.append(self.journal[-1])
        trade, = self.run_stream()
        self.assertEqual(trade["state"], "FLAT", trade)
        self.assertEqual((trade["entry_id"], trade["shares"], trade["exit_id"]), (1, 1, 2))
        self.assertEqual(trade["exit_reason"], "SAMPLED_STOP")
        self.assertFalse(trade["execution_allowed"])
        comparison = trade["exit_comparison"]
        self.assertEqual(comparison["state"], "MATCHED")
        self.assertEqual(len(comparison["outcomes"]), 3)
        context = trade["entry_context"]
        self.assertEqual(context["volume_bars"], 6)
        self.assertEqual(sum(context["directional_raw_volume"].values()), 9000)
        self.assertIsNotNone(context["window_vwap"])

    def test_book_timing_uses_last_required_callback_and_keeps_rejections(self):
        import csv
        import json
        from src.strategies.ross_momentum.observation_reports import trigger_files
        q = self.quotes[0]["first_complete"]
        q.update(ask_received_utc=iso(.4), bid_received_utc=iso(.6),
                 last_trade_epoch=NOW, last_trade_epoch_received_utc=iso(.75))
        self.facts.clear()
        rejected, = self.run_stream()
        self.assertNotIn("entry_id", rejected)
        self.assertEqual(rejected["entry_timing"], dict(close_to_review_s=.1, review_s=.1,
            review_to_book_s=.55, book_to_snapshot_s=.25, close_to_snapshot_s=1))
        q["ask_received_utc"] = iso(.1)
        invalid, = self.run_stream()
        lines = trigger_files(json.dumps(rejected)+"\n"+json.dumps(invalid))["ross_entry_timing.csv"]
        first, second = csv.DictReader(lines.splitlines())
        self.assertEqual(first["review_to_book_s"], "0.55")
        self.assertEqual(second["close_to_snapshot_s"], "")

    def test_gap_restarts_indicator_warmup(self):
        from src.strategies.common.candles.candle_types import Candle
        from src.strategies.ross_momentum.observation_handoff import _entry_context
        def candle(t):
            return Candle(3, 4, 2, 2.5, 100, datetime.fromtimestamp(NOW+t, timezone.utc))
        bars = [candle(i*10) for i in range(34)]
        self.assertIsNotNone(_entry_context(bars)["macd"])
        row = _entry_context(bars + [candle(350)])
        self.assertIsNone(row["macd"])
        self.assertEqual(row["volume_bars"], 1)
        self.assertEqual(row["directional_raw_volume"]["red"], 100)

    def test_saved_levels_cannot_override_rebuilt_signal(self):
        self.event["trigger_cents"] -= 1
        self.assertEqual(self.run_stream()[0]["state"], "SIGNAL_NOT_RECONFIRMED")

    def test_quote_before_review_and_missing_selection_are_blocked(self):
        q = self.quotes[0]["first_complete"]
        q["ask_received_utc"] = iso(.1)
        self.assertEqual(self.run_stream()[0]["state"], "BOOK_MISMATCH")
        q["ask_received_utc"] = iso(1)
        self.facts.clear()
        self.assertEqual(self.run_stream()[0]["state"], "SELECTION_EVIDENCE_MISSING")

    def test_three_window_archive_replay_does_not_assume_missing_volume_units(self):
        import csv
        import io
        import json
        from zipfile import ZipFile
        from src.strategies.ross_momentum.observation_windows import replay_windows

        archives = []
        for start in (-2400, -1500, -600):
            meta = dict(self.meta, version="5.0", phase="RTH", run="synthetic", source_sha256="test",
                        window_start=iso(start), window_end=iso(start+900), capture_start_utc=iso(start),
                        ny_date="2026-12-21", stream_study="V5_FOCUS_TRADES_5S", calibrations={})
            table = io.StringIO()
            for i, quote in enumerate(self.quotes):
                q = quote["direct_quote"]
                row = dict(q, time_utc=q["frozen_utc"], state="LIVE", broker_error="", feed_conflict="",
                           raw_volume="1000000")
                if not i:
                    writer = csv.DictWriter(table, fieldnames=list(row))
                    writer.writeheader()
                if start == -600:
                    writer.writerow(row)
            events = [r for r in self.journal
                      if iso(start) <= r.get("received_utc", iso(1)) < iso(start+900)]
            data = io.BytesIO()
            with ZipFile(data, "w") as z:
                z.writestr("observation.json", json.dumps(meta))
                z.writestr("focus_bars.jsonl", "".join(json.dumps(r)+"\n" for r in events))
                z.writestr("seconds.csv", table.getvalue())
                z.writestr("context.json", json.dumps(self.context if start == -600 else []))
                z.writestr("p01_evidence.jsonl", json.dumps(self.facts[0]) if start == -600 else "")
            archives.append(data)
        reports = replay_windows(archives, "XYZ", 42, "20261218")
        windows = json.loads(reports["windows.json"])
        self.assertEqual([w["callback_quality"]["status"] for w in windows], ["UNAVAILABLE"] * 3)
        self.assertFalse(any(w["callback_quality"]["execution_allowed"] for w in windows))
        results = list(map(json.loads, reports["ross_tests.jsonl"].splitlines()))
        joined, = [r for r in results if r["lane"] == "FOCUS_STREAM_SIM"]
        self.assertEqual(joined["state"], "SELECTION_EVIDENCE_MISSING")
        self.assertIn("VOLUME_UNVERIFIED", joined["reasons"])
        self.assertNotIn("entry_id", joined)
        self.assertIn("FOCUS_STREAM_SIM", reports["engine3_management.csv"])
        decisions = list(csv.DictReader(io.StringIO(reports["engine3_decisions.csv"])))
        rejected, = [r for r in decisions if r["experiment"] == "FOCUS_STREAM_SIM"]
        self.assertIn("VOLUME_UNVERIFIED", rejected["selection_reasons"])
        self.assertEqual(rejected["comparison_state"], "NOT_COMPARED")
        self.assertFalse(rejected["policy"] or rejected["gross_r"])
        direct = [r for r in decisions if r["experiment"] == "E3_DIRECT_SIM"]
        self.assertEqual({r["policy"] for r in direct}, {"FIXED_2R", "BREAKEVEN_2R", "TRAIL_1R"})

    def test_report_uses_one_common_entry_for_three_exit_policies(self):
        import csv
        import json
        from src.strategies.ross_momentum.observation_reports import trigger_files
        trade, = self.run_stream()
        report = trigger_files(json.dumps(trade))
        rows = list(csv.DictReader(report["engine3_decisions.csv"].splitlines()))
        self.assertEqual(len(rows), 3)
        self.assertEqual({r["comparison_state"] for r in rows}, {"MATCHED"})
        self.assertEqual({r["spread_cents"] for r in rows}, {"1"})
        self.assertEqual({r["event_id"] for r in rows}, {trade["event_id"]})
        self.assertTrue(all(r["observed_mae_r"] and r["gross_r"] for r in rows))

    def test_rejected_callback_does_not_retire_valid_subscription(self):
        bad = dict(self.journal[1], ohlc=["0"]*4)
        self.journal.insert(1, bad)
        self.journal.insert(2, dict(bad, kind="INVALID_BAR"))
        result, = self.run_stream()
        self.assertEqual((result["state"], result["exit_reason"]), ("FLAT", "SAMPLED_STOP"))

    def test_conflicting_duplicate_still_retires_subscription(self):
        self.journal.insert(2, dict(self.journal[1], volume="123"))
        self.assertEqual(self.run_stream(), [])

    def test_missing_or_malformed_feed_clock_blocks_entry_without_aborting_window(self):
        q = self.quotes[0]["first_complete"]
        for key in ("market_data_type_received_utc", "requested_utc"):
            old = q.pop(key)
            for invalid in (None, "", "broken"):
                with self.subTest(key=key, invalid=invalid):
                    if invalid is not None:
                        q[key] = invalid
                    result, = self.run_stream()
                    self.assertEqual(result["state"], "NO_BOUND_COMPLETE_QUOTE")
            q[key] = old

    def test_incomplete_reconnect_cannot_consume_first_protective_bid(self):
        stop = self.quotes[1]["direct_quote"]
        stop.update(connection_epoch=72, connection_start_utc=iso(1.1),
                    requested_utc=iso(1.2), market_data_type_received_utc=iso(1.3))
        for change in (dict(broker_error=354), dict(feed_conflict=True), dict(market_data_type_received_utc=None)):
            with self.subTest(change=change):
                bad = dict(stop, bid=3.0, **change)
                if bad["market_data_type_received_utc"] is None:
                    del bad["market_data_type_received_utc"]
                self.quotes.insert(1, dict(bad, direct_quote=bad, broker_error="", feed_conflict=""))
                trade, = self.run_stream()
                self.quotes.pop(1)
                self.assertEqual((trade["bid_cents"], trade["reconnect_count"]), (320, 1))
                self.assertTrue(trade["exit_after_reconnect"])

    def test_recovered_complete_bid_survives_malformed_direct_receipt(self):
        stop = self.quotes[1]["direct_quote"]
        stop.update(connection_epoch=72, connection_start_utc=iso(1.1),
                    requested_utc=iso(1.2), market_data_type_received_utc=iso(1.3))
        self.quotes[1].update(first_complete=stop, direct_quote=dict(stop, bid_received_utc="bad"))
        trade, = self.run_stream()
        self.assertEqual((trade["state"], trade.get("exit_id")), ("FLAT", 2))
        self.assertTrue(trade["exit_after_reconnect"])

    def test_reconnect_cannot_reenter_the_same_candle_cross(self):
        repeated = [dict(row, connection_epoch=72) for row in self.journal]
        self.journal.extend(repeated)
        q = dict(self.quotes[0]["first_complete"], connection_epoch=72, request_id=3)
        self.quotes.append(dict(q, first_complete=q, direct_quote=q))
        self.context.append(dict(self.context[0], connection_epoch=72, request_id=56))
        self.facts.append(dict(self.facts[0], connection_epoch=72, request_id=3,
                               receipt_ids={"daily": 56}))
        entries = [row["entry_id"] for row in self.run_stream() if "entry_id" in row]
        self.assertEqual(entries, [1])

    def test_resubscription_cannot_reenter_the_same_candle_cross(self):
        self.journal.extend([dict(row, request_id=800002) for row in self.journal])
        self.assertEqual([row["entry_id"] for row in self.run_stream() if "entry_id" in row], [1])

    def test_direct_bid_does_not_hide_later_complete_protective_bid(self):
        early = self.quotes[1]["direct_quote"]
        later = dict(early, frozen_utc=iso(3), last_trade_epoch=NOW+3,
                     last_trade_epoch_received_utc=iso(3), bid_received_utc=iso(3),
                     ask_received_utc=iso(3))
        early.update(bid=3.31)
        self.quotes[1]["first_complete"] = later
        trade, = self.run_stream()
        self.assertEqual(trade["state"], "FLAT")
        self.assertEqual((trade["exit_reason"], trade["exit_utc"], trade["valid_observations"]),
                         ("SAMPLED_STOP", iso(3), 3))

    def candle_case(self, prices, bid=3.31, received=20, interrupt=False, after=None):
        common = self.journal[0]
        if interrupt:
            self.journal.append(dict(common, kind="CANCEL", received_utc=iso(11)))
        for t in (10, 15):
            self.journal.append(dict(common, kind="TRADES_5S", start=str(NOW+t),
                                     ohlc=prices, volume="100", received_utc=iso(received)))
        if after:
            self.journal.append(dict(common, kind=after, received_utc=iso(20.5)))
        q = dict(self.quotes[1]["direct_quote"], bid=bid, request_id=21, last_trade_epoch=NOW+21,
                 frozen_utc=iso(21), bid_received_utc=iso(21), ask_received_utc=iso(21),
                 last_trade_epoch_received_utc=iso(21))
        self.quotes[1] = dict(q, direct_quote=q, first_complete=None)
        return self.run_stream()[0]["candle_exit_study"]

    def test_closed_red_at_later_bid(self):
        study = self.candle_case([3.32, 3.33, 3.30, 3.31])
        self.assertEqual(study["exit_reason"], "RED_CLOSE")
        self.assertEqual((study["hold_seconds"], study["gross_cents"]), (20, -1))
        self.assertGreater(study["missing_observation_seconds"], 0)
        self.assertFalse(study["execution_allowed"])
        self.assertEqual(study["depth"], "UNAVAILABLE")

    def test_green_topping_tail(self):
        study = self.candle_case([3.30, 3.40, 3.30, 3.32])
        self.assertEqual(study["exit_reason"], "TOPPING_TAIL")
        self.assertAlmostEqual(study["upper_wick_ratio"], .8)

    def test_no_candle_exit_on_late_bar(self):
        self.assertNotIn("exit_id", self.candle_case([3.32, 3.33, 3.30, 3.31], received=22))

    def test_disconnected_stream_does_not_sell(self):
        study = self.candle_case([3.32, 3.33, 3.30, 3.31], interrupt=True)
        self.assertEqual(study["coverage"], "INTERRUPTED")
        self.assertNotIn("exit_id", study)

    def test_protection_precedes_candle(self):
        study = self.candle_case([3.32, 3.33, 3.30, 3.31], bid=3.20)
        self.assertEqual(study["exit_reason"], "SAMPLED_STOP")

    def test_interrupted_between_signal_and_bid(self):
        for kind in ("CANCEL", "IB_ERROR"):
            with self.subTest(kind=kind):
                self.setUp()
                study = self.candle_case([3.32, 3.33, 3.30, 3.31], after=kind)
                self.assertEqual(study["coverage"], "INTERRUPTED")
                self.assertNotIn("exit_id", study)

    def volume_case(self, first, second, bid_time=31, cancel=False):
        for t, volume in ((10, 50), (15, 50), (20, first), (25, second)):
            prices = [3.30, 3.33, 3.30, 3.33] if t < 20 else [3.33, 3.33, 3.30, 3.31]
            self.journal.append(dict(self.journal[0], kind="TRADES_5S", start=str(NOW+t),
                                     ohlc=prices, volume=str(volume), received_utc=iso(t+5)))
            if cancel and t == 20:
                self.journal.append(dict(self.journal[0], kind="CANCEL", received_utc=iso(25.5)))
        q = dict(self.quotes[1]["direct_quote"], bid=3.31, request_id=bid_time,
                 last_trade_epoch=NOW+bid_time, frozen_utc=iso(bid_time), bid_received_utc=iso(bid_time),
                 ask_received_utc=iso(bid_time), last_trade_epoch_received_utc=iso(bid_time))
        self.quotes[1] = dict(q, direct_quote=q, first_complete=None)
        return self.run_stream()[0]

    def test_early_red_at_threshold(self):
        study = self.volume_case(120, 0, 26)["red_volume_study"]
        self.assertEqual(study["exit_reason"], "HEAVY_RED_5S")
        self.assertEqual(study["reference_green_volume"], 100)
        self.assertFalse(study["execution_allowed"])

    def test_early_red_cancelled_before_bid(self):
        study = self.volume_case(130, 0, 26, True)["red_volume_study"]
        self.assertEqual(study["coverage"], "INTERRUPTED")
        self.assertNotIn("exit_id", study)

    def test_closed_red_volume(self):
        study = self.volume_case(55, 65)["red_volume_study"]
        self.assertEqual(study["exit_reason"], "HEAVY_RED_10S")

    def test_light_red_does_not_force_volume_exit(self):
        trade = self.volume_case(60, 59)
        self.assertEqual(trade["candle_exit_study"]["exit_reason"], "RED_CLOSE")
        self.assertNotIn("exit_id", trade["red_volume_study"])
        self.assertEqual(trade["red_volume_study"]["light_red_held"], 1)

    def test_study_exports_distinct_probe_without_trade(self):
        rows = [self.journal[0]]
        for i, candle in enumerate(([3, 4, 3, 4], [4, 4, 3.5, 3.6], [3.6, 4.1, 3.6, 4.1])):
            for half in (0, 5):
                t = i * 10 + half
                rows.append(dict(rows[0], kind="TRADES_5S", start=str(NOW+t),
                                 ohlc=candle, volume="100", received_utc=iso(t+5)))
        probe, = stream_outcomes("XYZ", 42, rows, [], [], [], "20261218", include_probes=True)
        self.assertEqual(probe["lane"], "E2_PULLBACK_STUDY")
        self.assertEqual(probe["state"], "CLOSED_ABOVE")
        self.assertNotIn("entry_id", probe)
        self.assertFalse(probe["execution_allowed"])

    def test_cost_comparison_matches_one_entry_and_preserves_incomplete_paths(self):
        import csv
        import json
        from src.strategies.ross_momentum.observation_reports import trigger_files
        from src.strategies.ross_momentum.observation_handoff import _paired_review

        incomplete = self.volume_case(120, 10)
        self.assertEqual(incomplete["exit_review"]["status"], "INCOMPLETE")
        self.assertFalse(incomplete["exit_review"]["policies"])
        base = self.quotes[1]["direct_quote"]
        self.quotes = self.quotes[:1]
        for t in range(2, 33):
            bid = 3.28 if t == 32 else 3.30 if t >= 31 else 3.31
            q = dict(base, bid=bid, request_id=t, last_trade_epoch=NOW+t,
                     frozen_utc=iso(t), bid_received_utc=iso(t),
                     ask_received_utc=iso(t), last_trade_epoch_received_utc=iso(t))
            self.quotes.append(dict(q, direct_quote=q, first_complete=None))
        trade, = self.run_stream()
        result = trade["exit_review"]
        self.assertEqual(result["status"], "MATCHED", result)
        self.assertEqual(result["volume_minus_close_r"], 0.25)
        self.assertEqual(result["extra_hold_seconds"], -5)
        red = result["policies"]["RED_CLOSE_OR_TAIL"]
        self.assertEqual((red["giveback_r"], red["one_cent_worse_r"]), (.25, -.75))
        table = trigger_files(json.dumps(trade))["engine3_paired_exits.csv"]
        rows = list(csv.DictReader(table.splitlines()))
        self.assertEqual(len(rows), 5)
        self.assertEqual(sum(bool(r["volume_minus_close_r"]) for r in rows), 1)
        trade["red_volume_study"]["entry_id"] += 1
        self.assertEqual(_paired_review(trade)["status"], "DIFFERENT_ENTRY")

    def tutorial_case(self, bars, end, *, interruption=None, bid=3.31):
        for t, candle, volume in bars:
            self.journal.append(dict(self.journal[0], kind="TRADES_5S", start=str(NOW+t),
                                     ohlc=candle, volume=str(volume), received_utc=iso(t+5)))
        if interruption:
            self.journal.append(dict(self.journal[0], kind="IB_ERROR", received_utc=iso(interruption)))
        base = self.quotes[1]["direct_quote"]
        self.quotes = self.quotes[:1]
        for t in range(2, end+1):
            q = dict(base, bid=bid if t == end else 3.31, request_id=t, last_trade_epoch=NOW+t,
                     frozen_utc=iso(t), bid_received_utc=iso(t),
                     ask_received_utc=iso(t), last_trade_epoch_received_utc=iso(t))
            self.quotes.append(dict(q, direct_quote=q, first_complete=None))
        return self.run_stream()[0]

    def test_failed_break_needs_traded_push_and_later_quote(self):
        trade = self.tutorial_case([(5, [3.30,3.34,3.29,3.30], 80)], 11)
        study = trade["tutorial_exits"]["FAILED_BREAK"]
        self.assertEqual((study["exit_reason"], study["exit_id"]), ("FAILED_BREAK", 11))
        self.assertTrue(study["comparison_ready"])
        self.assertFalse(study["execution_allowed"])
        self.assertEqual(trade["entry_context"]["minute_macd"]["status"], "UNAVAILABLE")

    def test_touch_does_not_prove_break(self):
        trade = self.tutorial_case([(5, [3.30,3.30,3.29,3.30], 80)], 11)
        self.assertFalse(trade["tutorial_exits"]["FAILED_BREAK"]["observed_exit"])

    def test_developing_tail_and_interruption(self):
        for cancel in (None, 15.5):
            self.setUp()
            trade = self.tutorial_case([(10, [3.30,3.39,3.30,3.32], 80)], 16, interruption=cancel)
            study = trade["tutorial_exits"]["DEVELOPING_TAIL"]
            self.assertEqual(study["observed_exit"], cancel is None)
            if not cancel:
                self.assertEqual(study["signal_interval_seconds"], 5)
                self.assertEqual(study["bar_delivery_s"], 0)
                self.assertEqual(study["signal_to_bid_s"], 1)
                self.assertEqual(study["bid_to_snapshot_s"], 0)
            else:
                self.assertNotIn("signal_minute_macd", study)
                self.assertNotIn("signal_to_bid_s", study)

    def test_delayed_candle_separates_transport_and_next_bid(self):
        self.journal.append(dict(self.journal[0], kind="TRADES_5S", start=str(NOW+10),
                                 ohlc=[3.30,3.39,3.30,3.32], volume="80", received_utc=iso(17.25)))
        study = self.tutorial_case([], 18)["tutorial_exits"]["DEVELOPING_TAIL"]
        self.assertEqual(study["exit_id"], 18)
        self.assertEqual(study["bar_delivery_s"], 2.25)
        self.assertEqual(study["signal_to_bid_s"], .75)

    def test_conflicting_repeat_before_bid_invalidates_candidate(self):
        for volume in (80, 81):
            self.setUp()
            bars = [(10, [3.30,3.39,3.30,3.32], v) for v in (80, volume)]
            study = self.tutorial_case(bars, 16)["tutorial_exits"]["DEVELOPING_TAIL"]
            self.assertEqual(study["observed_exit"], volume == 80)
            self.assertEqual(study["comparison_ready"], volume == 80)
            if volume == 81:
                self.assertEqual(study["coverage"], "INTERRUPTED")
                self.assertNotIn("signal_minute_macd", study)

    def test_red_does_not_imply_lower_low(self):
        bars = [(10,[3.30,3.36,3.29,3.35],50),(15,[3.35,3.36,3.34,3.36],50),
                (20,[3.36,3.36,3.29,3.32],101),(25,[3.32,3.32,3.28,3.30],1)]
        trade = self.tutorial_case(bars, 31)
        a = trade["tutorial_exits"]
        self.assertEqual(a["PREVIOUS_GREEN"]["exit_id"], 26)
        self.assertEqual(a["LOWER_LOW"]["exit_id"], 31)
        self.assertAlmostEqual(a["LOWER_LOW"]["prior_low"], 3.29)
        self.assertFalse(trade["red_volume_study"].get("exit_id"))

    def test_three_shrinking_green_bodies_and_report(self):
        import csv
        import json
        from src.strategies.ross_momentum.observation_reports import trigger_files
        bars = [(10+i*10+j,candle,50) for i,candle in enumerate(
            ([3.30,3.36,3.30,3.36],[3.36,3.39,3.36,3.39],[3.39,3.40,3.39,3.40])) for j in (0,5)]
        trade = self.tutorial_case(bars, 41)
        study = trade["tutorial_exits"]["GREEN_SLOWDOWN"]
        self.assertEqual(study["green_bodies"], [.06,.03,.01])
        self.assertTrue(study["observed_exit"])
        rows = trigger_files(json.dumps(trade))["engine3_tutorial_exits.csv"]
        self.assertEqual(len(list(csv.DictReader(rows.splitlines()))), 5)

    def test_protection_preempts_developing_tail(self):
        trade = self.tutorial_case([(10,[3.30,3.39,3.30,3.32],80)], 16, bid=3.27)
        for study in trade["tutorial_exits"].values():
            self.assertEqual(study["exit_reason"], "SAMPLED_STOP")
            self.assertFalse(study["observed_exit"])

    def test_failed_break_does_not_use_pre_entry_bar_or_late_failure(self):
        rows = [(0,[3.31,3.35,3.29,3.29],100)]
        rows += [(t,[3.31,3.33,3.31,3.32],100) for t in (5,10)]
        rows.append((15,[3.31,3.34,3.29,3.29],100))
        result = self.tutorial_case(rows, 21)["tutorial_exits"]["FAILED_BREAK"]
        self.assertFalse(result["observed_exit"])

    def test_exits_never_use_a_future_minute(self):
        trade = self.tutorial_case([(10,[3.30,3.39,3.30,3.32],80)],16)
        signal = trade["tutorial_exits"]["DEVELOPING_TAIL"]
        self.assertEqual(signal["signal_minute_macd"]["status"], "UNAVAILABLE")
        self.assertEqual(signal["signal_minute_macd"]["consecutive_bars"], 30)
