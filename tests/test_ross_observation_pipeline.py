"""Contract tests for the offline Ross observer. No transport or account access."""
from datetime import datetime, timezone
from unittest import TestCase

from src.strategies.ross_momentum.observation_replay import experiments


OPEN = int(datetime(2026, 12, 21, 14, 40, tzinfo=timezone.utc).timestamp())
PREVIOUS = "20261218"


def stamp(offset):
    return datetime.fromtimestamp(OPEN + offset, timezone.utc).isoformat()


def quote(request_id, offset, bid, ask):
    at = stamp(offset)
    tick = dict(symbol="XYZ", con_id=42, request_id=request_id, market_data_type=1,
                frozen_utc=at, bid_received_utc=at, ask_received_utc=at,
                last_trade_epoch=str(OPEN + offset), last_trade_epoch_received_utc=at,
                bid=bid, ask=ask, last=(bid + ask) / 2)
    return dict(tick, rank=1, first_complete=tick)


def history(request_id, kind, size, count, tail):
    bars = [(325, 327, 323, 325, 1000)] * (count - len(tail)) + tail
    end = OPEN + 10 if size == 10 else OPEN
    return dict(
        symbol="XYZ", con_id=42, request_id=request_id, kind=kind, state="COMPLETE",
        requested_utc=stamp(10), ended_utc=stamp(10),
        items=[dict(date=str(end - (count-i)*size), received_utc=stamp(10),
                    ohlc=[n/100 for n in bar[:4]], volume=bar[4])
               for i, bar in enumerate(bars)],
    )


class ObservationPipelineTest(TestCase):
    def setUp(self):
        # ABCD impulse, retracement and continuation on two completed streams.
        closes = (317, 310, 300, 311, 320, 329, 326, 322, 319, 323, 328)
        tail = [(c-1, c+1, c-2, c, 1500 if i < 6 else 500) for i, c in enumerate(closes)]
        self.context = [
            history(51, "minute", 60, 35, tail + [(329, 333, 328, 332, 1600)]),
            history(52, "ten_second", 10, 90, [(328, 330, 326, 329, 1000),
                                                (330, 336, 330, 335, 4500)]),
            dict(symbol="XYZ", con_id=42, request_id=55, kind="daily", state="COMPLETE",
                 ended_utc=stamp(0), items=[dict(date=PREVIOUS, ohlc=[3, 3, 3, 3])]),
        ]
        self.quotes = [quote(1, 10, 3.34, 3.36), quote(2, 20, 3.10, 3.12)]
        self.evidence = dict(
            symbol="XYZ", con_id=42, request_id=1, frozen_utc=stamp(10),
            receipt_ids={"daily": 55}, review_ready=True, quote_valid=True,
            volume_status="TWS_CALIBRATED", volume=1_000_000,
            rvol_status="VERIFIED", rvol_20d=6, float_status="CORROBORATED",
            float_shares=8_000_000, catalyst={"status": "ISSUER_EVENT"},
        )

    def replay(self, evidence):
        rows = list(experiments(self.quotes, self.context, evidence, PREVIOUS, pins=("XYZ",)))
        self.assertTrue(rows)
        self.assertTrue(all(row["execution_allowed"] is False for row in rows))
        self.assertFalse(any(row["state"] == "ERROR" for row in rows))
        return rows

    def test_ranked_abcd_is_linked_once_from_pattern_to_exit(self):
        rows = self.replay([self.evidence])
        shadow, = [r for r in rows if r["lane"] == "E1_E2_E3_SHADOW" and r["state"] == "CONFIRMED"]
        signal, = [r for r in rows if r["lane"] == "E2_TRIGGER" and r["family"] == "ABCD"
                   and r["source"] == shadow["lane"]]
        trade, = [r for r in rows if r["lane"] == "SEQUENTIAL_SIM" and r["family"] == "ABCD"]
        self.assertEqual(signal["event_id"], trade["event_id"])
        self.assertEqual((signal["request_id"], signal["history_ids"]), (1, [51, 52]))
        self.assertEqual((signal["trigger_cents"], signal["stop_cents"]), (330, 317))
        self.assertEqual((trade["entry_id"], trade["exit_id"], trade["shares"]), (1, 2, 1))
        self.assertEqual((trade["ask_cents"], trade["bid_cents"], trade["gross_cents"]), (336, 310, -26))
        self.assertEqual(trade["state"], "FLAT")

    def test_missing_or_mismatched_evidence_keeps_independent_tests_only(self):
        for evidence in ([], [dict(self.evidence, con_id=43)], [dict(self.evidence, frozen_utc=stamp(9))]):
            with self.subTest(evidence=evidence):
                rows = self.replay(evidence)
                self.assertTrue(any(r["lane"] == "E2_TRIGGER" and r["source"] == "E2_SYMBOL"
                                    and r["family"] == "ABCD" for r in rows))
                direct, = [r for r in rows if r["lane"] == "E3_DIRECT_SIM"]
                self.assertEqual((direct["shares"], direct["state"]), (1, "FLAT"))
                self.assertNotIn("event_id", direct)
                self.assertFalse(any(r["lane"] == "SEQUENTIAL_SIM" for r in rows))
                self.assertTrue(any(r["lane"] == "E1_E2_E3_SHADOW"
                                    and r["state"] == "SELECTION_EVIDENCE_MISSING" for r in rows))

    def test_chart_arriving_after_entry_cannot_be_backdated(self):
        self.context[1]["ended_utc"] = stamp(11)
        rows = self.replay([self.evidence])
        self.assertTrue(any(r["lane"] == "E2_TRIGGER" and r["family"] == "ABCD"
                            and r["source"] == "E2_SYMBOL" for r in rows))
        self.assertTrue(any(r["lane"] == "E1_E2_E3_SHADOW" and r["request_id"] == 1
                            and r["state"] == "NO_PRIOR_HISTORY" for r in rows))
        self.assertFalse(any(r["lane"] == "SEQUENTIAL_SIM" for r in rows))

    def test_missing_volume_after_entry_does_not_disable_trailing_exit(self):
        self.quotes = self.quotes[:1]
        for i, seconds, bid in ((2,20,3.60), (3,30,3.40)):
            sample = quote(i,seconds,bid,round(bid+0.01,2))
            sample["direct_quote"] = sample.pop("first_complete")
            self.quotes.append(sample)
        rows = self.replay([self.evidence])
        trade, = [r for r in rows if r["lane"]=="SEQUENTIAL_SIM" and r["family"]=="ABCD"]
        self.assertEqual((trade["exit_reason"],trade["gross_cents"]), ("TRAILING_STOP",4))
        self.assertEqual([x["stop_cents"] for x in trade["stop_events"]], [317,341,341])

    def test_duplicate_pillar_receipt_cannot_authorize_a_plan(self):
        rows = self.replay([self.evidence,dict(self.evidence,rvol_20d=1)])
        self.assertFalse(any(r["lane"]=="SEQUENTIAL_SIM" for r in rows))
        self.assertTrue(any(r["lane"]=="E2_TRIGGER" for r in rows))
        self.assertTrue(any(r["lane"]=="E1_SELECTION" and "UNBOUND_SELECTION_EVIDENCE" in r["reasons"]
                            for r in rows))

    def test_reports_keep_direct_and_sequential_experiments_separate(self):
        import csv
        import json
        from src.strategies.ross_momentum.observation_reports import trigger_files
        rows = self.replay([self.evidence])
        output = trigger_files("".join(json.dumps(row)+"\n" for row in rows))
        def read(key):
            return list(csv.DictReader(output[key].splitlines()))
        selections = read("engine1_selection.csv")
        self.assertEqual((selections[0]["rank"], selections[0]["rvol_status"]), ("1","PASS"))
        events = read("engine2_triggers.csv")
        trades = read("engine3_management.csv")
        self.assertTrue({"entry_utc", "exit_utc", "timeout_due_utc", "open_reason",
                         "exit_bid_to_snapshot_s", "timeout_to_bid_s"}.issubset(trades[0]))
        abc, = [t for t in trades if t["family"]=="ABCD"]
        self.assertEqual((abc["exit_stop_cents"], abc["stop_shortfall_cents"]), ("317", "7"))
        self.assertTrue(any(e["event_id"]==abc["event_id"] for e in events))
        self.assertTrue(any(t["experiment"]=="E3_DIRECT_SIM" and not t["event_id"] for t in trades))

    def test_conflicting_sim_receipts_never_replace_a_trade(self):
        import csv
        import json
        from src.strategies.ross_momentum.observation_reports import trigger_files
        rows = self.replay([self.evidence])
        trade = next(r for r in rows if r["lane"] == "SEQUENTIAL_SIM" and r["family"] == "ABCD")
        event = next(r for r in rows if r["lane"] == "E2_TRIGGER"
                     and r["source"] == "E1_E2_E3_SHADOW" and r["event_id"] == trade["event_id"])
        for receipts in ([dict(trade, symbol="OTHER")], [trade, dict(trade, gross_cents=123456)]):
            report = trigger_files("\n".join(map(json.dumps, [event, *receipts])))
            row, = csv.DictReader(report["engine2_triggers.csv"].splitlines())
            self.assertEqual((row["sim_state"], row["gross_cents"]), ("LINK_CONFLICT", ""))
            summary = json.loads(report["engine2_summary.json"])
            self.assertEqual((summary["linked_sim_count"], summary["link_conflict_count"]), (0, 1))

    def test_complete_bid_after_direct_receipt_can_stop_both_paths(self):
        self.quotes[1]["direct_quote"] = quote(2, 15, 3.34, 3.36)["first_complete"]
        rows = self.replay([self.evidence])
        for lane, family in (("SEQUENTIAL_SIM", "ABCD"), ("E3_DIRECT_SIM", "MANUAL")):
            trade, = [r for r in rows if r["lane"] == lane and r["family"] == family]
            self.assertEqual((trade["state"], trade["exit_reason"], trade["bid_cents"]),
                             ("FLAT", "SAMPLED_STOP", 310))
            self.assertEqual(trade["exit_utc"], stamp(20))

    def window(self, second=False, *, offset=301, no_last=False, no_bid=False, state="LIVE", **changes):
        import csv
        import io
        import json
        from zipfile import ZipFile
        start = 300 if second else -600
        meta = dict(window_start=stamp(start), window_end=stamp(start+900),
                    capture_start_utc=stamp(start), version="5.0", phase="RTH", run="sample",
                    connection_epoch=71, source_sha256="fixture", ny_date="2026-12-21",
                    execution_allowed=False)
        meta.update(changes)
        tick = quote(1, offset, 3.10, 3.12) if second else self.quotes[0]
        row = dict(tick["first_complete"], time_utc=tick["frozen_utc"], rank=1,
                   state=state, broker_error="", feed_conflict="", raw_volume="1000000")
        if no_bid:
            row["bid"] = ""
        if no_last:
            row["last"] = ""
        table = io.StringIO()
        writer = csv.DictWriter(table, fieldnames=list(row))
        writer.writeheader()
        writer.writerow(row)
        daily = self.context[-1]
        daily["requested_utc"] = stamp(-1)
        from datetime import timedelta
        prior = datetime.strptime(PREVIOUS, "%Y%m%d")
        days = [prior - timedelta(days=i) for i in range(35)]
        dates = [d.strftime("%Y%m%d") for d in days
                 if d.weekday() < 5 and d.strftime("%Y%m%d") != "20261126"][:20]
        daily.update(duration="35 D", bar_size="1 day", use_rth=1, what="TRADES", format_date=1,
                     items=[dict(date=d, ohlc=[3]*4, volume="160000", received_utc=stamp(0))
                            for d in reversed(dates)])
        fact = dict(self.evidence, execution_allowed=False, selected_dates=dates,
                    connection_epoch=71, raw_total="3200000", total_shares=3200000, rvol_20d=6.25)
        buf = io.BytesIO()
        with ZipFile(buf, "w") as archive:
            archive.writestr("observation.json", json.dumps(meta))
            archive.writestr("context.json", json.dumps([] if second else self.context))
            archive.writestr("p01_evidence.jsonl", "" if second else json.dumps(fact))
            archive.writestr("seconds.csv", table.getvalue())
        return buf

    def test_missing_archived_calibration_cannot_enable_selection_or_suppress_stops(self):
        import json
        from src.strategies.ross_momentum.observation_windows import replay_windows
        data = replay_windows([self.window(calibrations={}), self.window(True)], "XYZ", 42, PREVIOUS)
        rows = [json.loads(line) for line in data["ross_tests.jsonl"].splitlines()]
        self.assertFalse(any(r["lane"] == "SEQUENTIAL_SIM" for r in rows))
        selection, = [r for r in rows if r["lane"] == "E1_SELECTION"]
        for key in ("volume", "rvol"):
            self.assertEqual(selection["pillars"][key]["status"], "UNKNOWN")
        trade, = [r for r in rows if r["lane"] == "E3_DIRECT_SIM"]
        self.assertEqual(trade["exit_reason"], "SAMPLED_STOP")

    def test_abcd_exit_crosses_file_boundary_without_new_selection(self):
        import json
        from src.strategies.ross_momentum.observation_windows import replay_windows
        report = replay_windows([self.window(), self.window(True)], "XYZ", 42, PREVIOUS)
        rows = list(map(json.loads, report["ross_tests.jsonl"].splitlines()))
        for lane, family in (("SEQUENTIAL_SIM", "ABCD"), ("E3_DIRECT_SIM", "MANUAL")):
            trade, = [r for r in rows if r["lane"] == lane and r["family"] == family]
            self.assertEqual((trade["entry_id"], trade["exit_id"]), (1, 2))
            self.assertEqual((trade["exit_reason"], trade["bid_cents"]), ("SAMPLED_STOP", 310))
            self.assertEqual(trade["missing_seconds_before_exit"], 290)
            self.assertFalse(trade["execution_allowed"])

    def test_reject_unrelated_or_nonconsecutive_windows(self):
        from src.strategies.ross_momentum.observation_windows import replay_windows
        for other in (self.window(), self.window(True, run="other"),
                      self.window(True, connection_epoch=72), self.window(True, phase="CLOSED")):
            with self.assertRaises(ValueError):
                replay_windows([self.window(), other], "XYZ", 42, PREVIOUS)

    def test_disconnect_partial_window_and_reused_id_stop_without_last(self):
        import json
        from src.strategies.ross_momentum.observation_windows import replay_windows
        # A genuine V5 disconnect seals a partial segment. The next
        # subscription starts inside the same nominal quarter-hour.
        def archives():
            return [self.window(),
                    self.window(True, status="PARTIAL", end_reason="DISCONNECTED",
                                capture_end_utc=stamp(320), offset=301),
                    self.window(True, capture_start_utc=stamp(360), offset=361,
                                connection_epoch=(OPEN+355)*10**9, no_last=True)]
        with self.assertRaises(ValueError):
            replay_windows(archives(), "XYZ", 42, PREVIOUS)
        paths = archives()
        # The interrupted segment has no usable price for this contract.
        paths[1] = self.window(True, status="PARTIAL", end_reason="DISCONNECTED",
                               capture_end_utc=stamp(320), offset=301, no_bid=True)
        report = replay_windows(paths, "XYZ", 42, PREVIOUS, allow_reconnect=True)
        rows = list(map(json.loads, report["ross_tests.jsonl"].splitlines()))
        trade, = [r for r in rows if r["lane"] == "SEQUENTIAL_SIM" and r["family"] == "ABCD"]
        self.assertEqual((trade["exit_id"], trade["exit_reason"]), (3, "SAMPLED_STOP"))
        self.assertEqual(trade["reconnect_count"], 1)
        self.assertTrue(trade["exit_after_reconnect"])
        self.assertEqual(trade["missing_seconds_before_exit"], 350)
        self.assertEqual(len(json.loads(report["windows.json"])), 3)
        self.assertEqual(len([r for r in rows if r["lane"] == "E2_COVERAGE"]), 3)

    def test_reconnect_requires_documented_gap_and_matching_run(self):
        from src.strategies.ross_momentum.observation_windows import replay_windows
        for change in (dict(run="different"), dict(connection_epoch=71),
                       dict(connection_epoch=(OPEN+12)*10**9)):
            updated = dict(connection_epoch=(OPEN+290)*10**9)
            updated.update(change)
            with self.assertRaises(ValueError):
                replay_windows([self.window(status="PARTIAL", end_reason="LOST_SESSION",
                                            capture_end_utc=stamp(30)), self.window(True, **updated)],
                               "XYZ", 42, PREVIOUS, allow_reconnect=True)
        with self.assertRaises(ValueError):
            replay_windows([self.window(), self.window(True, connection_epoch=(OPEN+290)*10**9)],
                           "XYZ", 42, PREVIOUS, allow_reconnect=True)

    def test_missing_last_state_retains_live_stop_without_selection(self):
        import json
        from src.strategies.ross_momentum.observation_windows import replay_windows
        files = [self.window(), self.window(True, state="MISSING", no_last=True)]
        result = replay_windows(files, "XYZ", 42, PREVIOUS)
        rows = list(map(json.loads, result["ross_tests.jsonl"].splitlines()))
        trade, = [r for r in rows if r["lane"] == "SEQUENTIAL_SIM" and r["family"] == "ABCD"]
        self.assertEqual((trade["exit_id"], trade["exit_reason"]), (2, "SAMPLED_STOP"))
        self.assertFalse(any(r["lane"] == "E1_SELECTION" and r["request_id"] == 2 for r in rows))

    def test_abcd_completed_close_comparison(self):
        import csv
        import json
        from src.strategies.ross_momentum.observation_reports import trigger_files
        for close, bid, end, expected in (
            (3.74, 3.74, 20, "ABCD_2R"),
            (3.74, 3.73, 20, None),
            (3.73, 3.74, 20, None),
            (3.29, 3.28, 20, "ABCD_FAILED_BREAK"),
            (3.30, 3.28, 20, None),
            (3.29, 3.28, 22, None),
            (3.29, 3.10, 20, "SAMPLED_STOP"),
        ):
            with self.subTest(close=close, bid=bid, end=end):
                self.setUp()
                self.quotes[1] = quote(2, 21, bid, round(bid+.01, 2))
                self.context.append(dict(symbol="XYZ", con_id=42, request_id=60, kind="ten_second",
                    state="COMPLETE", requested_utc=stamp(20), ended_utc=stamp(end),
                    items=[dict(date=str(OPEN+10), received_utc=stamp(end),
                                ohlc=[3.36, 3.8, 3.2, close], volume=1000)]))
                rows = self.replay([self.evidence])
                trade, = [r for r in rows if r["lane"] == "SEQUENTIAL_SIM" and r["family"] == "ABCD"]
                study = trade["abcd_comparison"]
                self.assertEqual(study["target_cents"], 374)
                self.assertEqual(study.get("exit_reason"), expected)
                report = trigger_files("\n".join(map(json.dumps, rows)))
                line, = csv.DictReader(report["engine3_abcd_comparison.csv"].splitlines())
                self.assertEqual(line["exit_reason"], expected or "")
                self.assertEqual(line["event_id"], trade["event_id"])

    def test_abcd_comparison_does_not_inherit_timeout(self):
        self.quotes[1] = quote(2, 140, 3.34, 3.36)
        rows = self.replay([self.evidence])
        trade, = [r for r in rows if r["lane"] == "SEQUENTIAL_SIM" and r["family"] == "ABCD"]
        self.assertEqual(trade["exit_reason"], "TEST_TIMEOUT")
        self.assertEqual(trade["abcd_comparison"]["state"], "OPEN_NO_OBSERVED_EXIT")
        self.assertEqual(trade["abcd_comparison"]["observed_bars"], 0)

    def test_abcd_comparison_requires_unambiguous_bars_available_by_bid(self):
        from src.strategies.ross_momentum.observation_replay import _abcd_closes

        def history_at(end, *, opened=OPEN+10, high=3.8, close=3.74, volume=1000):
            return dict(kind="ten_second", state="COMPLETE", requested_utc=stamp(20),
                        ended_utc=stamp(end), items=[dict(date=opened, received_utc=stamp(end),
                        ohlc=[3.36, high, 3.2, close], volume=volume)])

        def observed(records, bid=21, trade=21, **extra):
            sample = dict(bid_received_utc=stamp(bid), last_trade_epoch=str(OPEN+trade), **extra)
            lookup = _abcd_closes(records, datetime.fromisoformat(stamp(10)))
            return lookup(datetime.fromisoformat(stamp(21)), sample)

        bar = history_at(20)
        self.assertEqual(observed([bar])[1], 374)
        self.assertIsNone(observed([history_at(21)], bid=20))
        self.assertIsNone(observed([bar], trade=19))
        self.assertIsNone(observed([bar], connection_start_utc=stamp(15)))
        self.assertIsNone(observed([history_at(20, opened=OPEN+10.5)]))
        self.assertIsNone(observed([history_at(20, volume=-1)]))
        self.assertIsNone(observed([history_at(20, high=float("inf"))]))
        self.assertIsNone(observed([bar, history_at(21, high=3.9)]))
        self.assertIsNone(observed([bar, history_at(21, close=3.75)], bid=20))
        self.assertEqual(observed([bar, history_at(22, close=3.75)])[1], 374)
        self.assertEqual(observed([bar, history_at(21)], bid=20)[1], 374)

    def test_unknown_catalyst_is_chart_research_only(self):
        import csv
        import json
        from src.strategies.ross_momentum.observation_reports import trigger_files
        unknown = dict(self.evidence, catalyst={"status": "UNKNOWN"}, review_ready=False)
        for fact, count in ((unknown, 1), (dict(unknown, rvol_20d=4), 0),
                            (dict(unknown, catalyst={"status": "VETO"}), 0)):
            rows = self.replay([fact])
            self.assertFalse(any(r["lane"] == "SEQUENTIAL_SIM" for r in rows))
            files = trigger_files("\n".join(map(json.dumps, rows)))
            entries = [r for r in csv.DictReader(files["ross_handoff.csv"].splitlines())
                       if r["lane"] == "CATALYST_UNKNOWN_STUDY"]
            self.assertEqual(len(entries), count)
            if entries:
                self.assertEqual(entries[0]["state"], "CHART_ONLY")
                self.assertIn("ABCD", entries[0]["chart_events"])


class ArchivedFloatTest(TestCase):
    def test_provider_pair_bound_to_decision_and_threshold(self):
        from src.strategies.ross_momentum.observation_windows import _float_pair
        at = datetime.fromtimestamp(OPEN, timezone.utc)
        fact = dict(symbol="XYZ", con_id=42, float_shares=20000000)
        first = dict(fact, shares=19700000, requested_utc=stamp(0), received_utc=stamp(0),
                     provider="FINVIZ", display="19,700,000", url="https://finviz.com/quote.ashx?t=XYZ", page_sha256="f"*64)
        other = dict(first, provider="STOCKANALYSIS", shares=20000000, display="20,000,000",
                     url="https://stockanalysis.com/stocks/xyz/statistics/", page_sha256="e"*64)

        def check(row):
            return _float_pair(dict(float_receipts=[row, other]), fact, at, at)

        self.assertTrue(check(first))
        for changes in (dict(provider="STOCKANALYSIS"), dict(issue="HTTPError"), dict(con_id=1),
                        dict(page_sha256=""), dict(shares=19000000), dict(received_utc=stamp(1)),
                        dict(requested_utc=stamp(-1)), dict(shares=True)):
            self.assertFalse(check(dict(first, **changes)))
        other["display"] = "20.00M"
        self.assertFalse(check(first))
        other["display"] = "20,000,000"
        fact["float_shares"] = 20000001
        self.assertFalse(check(dict(first, shares=20000001, display="20,000,001")))


class ArchivedCalibrationTest(TestCase):
    def setUp(self):
        from src.ibkr.volume_calibration import SCHEMA, HISTORICAL_BASIS
        self.scope = dict(con_id=42, client_id=71, connection_epoch=71, server_version=199)
        self.watch = dict(self.scope, request_id=8, symbol="XYZ", tick_type=8, raw_value=12345,
                          source="IBKR_NATIVE_TICK_SIZE", sdk_distribution="10.50.2",
                          security_type="STK", currency="USD", primary_exchange="NASDAQ",
                          market_data_status="LIVE", session_basis="IBKR_CURRENT_TRADING_DAY_CUMULATIVE",
                          received_at_utc=stamp(0), market_timestamp_utc=stamp(0))
        history = dict(self.scope, request_id=55, end_received=True, completed_at_utc=stamp(1),
                       bars=[[PREVIOUS, 160000]], basis=HISTORICAL_BASIS)
        self.comparison = dict(tws_build="10.50", con_id=42, watchlist_observed_at=stamp(0),
                               watchlist_shares=12345, historical_bar_date=PREVIOUS,
                               historical_bar_shares=160000, watchlist_shares_setting=True,
                               historical_shares_setting=True)
        self.record = dict(schema=SCHEMA, probe=dict(watchlist=self.watch, history=history),
                           comparison=self.comparison)
        self.cal = dict(symbol="XYZ", primary_exchange="NASDAQ", available_utc=stamp(2),
                        source="LOCAL_TWS_OCR", record=self.record)
        self.meta = dict(self.scope, status="SAMPLED", calibrations={"42": self.cal})
        self.tick = dict(symbol="XYZ", con_id=42, primary_exchange="NASDAQ", frozen_utc=stamp(3))

    def bound(self, **changes):
        import json
        from hashlib import sha256
        from src.strategies.ross_momentum.observation_windows import _volume_bound
        self.cal["id"] = sha256(json.dumps(self.record, sort_keys=True).encode()).hexdigest()
        fact = dict(calibration_id=self.cal["id"])
        fact.update(changes)
        return _volume_bound(self.meta, fact, self.tick, datetime.fromisoformat(stamp(-1)))

    def test_archive_revalidates_native_scope_and_independent_comparison(self):
        self.assertTrue(self.bound())
        self.assertFalse(self.bound(calibration_id="a"*64))
        for mapping, key, value in ((self.cal, "available_utc", stamp(4)),
                                    (self.cal, "available_utc", stamp(0)),
                                    (self.watch, "connection_epoch", 72),
                                    (self.meta, "server_version", 198),
                                    (self.meta, "status", "PARTIAL"),
                                    (self.tick, "primary_exchange", "AMEX"),
                                    (self.comparison, "watchlist_shares", 12344),
                                    (self.comparison, "historical_bar_shares", 160001)):
            with self.subTest(field=key):
                original = mapping[key]
                mapping[key] = value
                self.assertFalse(self.bound())
                mapping[key] = original
