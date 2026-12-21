"""Synthetic receipts only. No TWS session or execution authority."""
from datetime import datetime, timezone
from unittest import TestCase
from src.strategies.ross_momentum.observation_replay import chart, experiments

NOW = int(datetime(2026, 12, 21, 14, 40, tzinfo=timezone.utc).timestamp())


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def sample(i, seconds, price, rank=1):
    t = NOW + seconds
    q = dict(symbol="XYZ", con_id=42, request_id=i, rank=rank, bid=price, ask=3.32,
             last=3.31, market_data_type=1, last_trade_epoch=str(t), frozen_utc=iso(t),
             last_trade_epoch_received_utc=iso(t), bid_received_utc=iso(t), ask_received_utc=iso(t))
    return dict(q, first_complete=q)


def pair():
    result = []
    for i, (kind, seconds) in enumerate((("minute", 60), ("ten_second", 10)), 51):
        bars = [(3., 3.05, 2.98, 3.02)] * 21
        bars += [(3., 3.08, 2.98, 3.05), (3.05, 3.2, 3.05, 3.19), (3.19, 3.30, 3.18, 3.29)]
        bars += [(3.29, 3.30, 3.28, 3.29)] * 5 + [(3.29, 3.32, 3.29, 3.31)]
        items = [dict(date=str(NOW-j*seconds), ohlc=b, volume=1500 if j == 1 else 1000,
                      received_utc=iso(NOW)) for j, b in zip(range(30, 0, -1), bars)]
        result.append(dict(kind=kind, symbol="XYZ", con_id=42, request_id=i, state="COMPLETE",
                           items=items, requested_utc=iso(NOW), ended_utc=iso(NOW)))
    return result


class ReplayTest(TestCase):
    def test_symbol_only_without_quotes_or_pillars(self):
        rows = list(experiments([], pair(), [], "20261218", ("XYZ",)))
        review, = [r for r in rows if r["lane"] == "E2_SYMBOL"]
        self.assertEqual(review["state"], "EVALUATED")
        self.assertTrue(any(p["detected"] and p["family"] == "BULL_FLAG" for p in review["patterns"]))
        self.assertFalse(any(r["lane"] == "SEQUENTIAL_SIM" for r in rows))

    def test_outside_scanner_direct_stop_timeout_and_open(self):
        for age, bid, expected in ((1, 3.20, "SAMPLED_STOP"), (121, 3.31, "TEST_TIMEOUT"),
                                   (0, 3.20, None)):
            q = [sample(1, 0, 3.31, None), sample(2, age, bid, None)]
            rows = list(experiments(q, [], [], "20261218", ("XYZ",)))
            self.assertEqual(rows[0].get("exit_reason"), expected)
            self.assertEqual(rows[0]["state"], "FLAT" if expected else "OPEN_NO_OBSERVED_EXIT")
            self.assertFalse(any(r["execution_allowed"] for r in rows))

    def test_no_future_or_partial_history(self):
        slow, fast = pair()
        fast["items"].append(dict(fast["items"][0], date=str(NOW)))
        records = dict(minute=slow, ten_second=fast)
        at = datetime.fromtimestamp(NOW, timezone.utc)
        self.assertEqual(len(chart(records, at)["10s"]), 30)
        slow["ended_utc"] = iso(NOW+1)
        with self.assertRaises(ValueError):
            chart(records, at)

    def test_shadow_through_confirmed_setup_and_close(self):
        daily = dict(kind="daily", symbol="XYZ", con_id=42, request_id=55, state="COMPLETE",
                     ended_utc=iso(NOW), items=[dict(date="20261218", ohlc=[3, 3, 3, 3])])
        e = dict(symbol="XYZ", con_id=42, request_id=1, review_ready=True, volume_status="TWS_CALIBRATED",
                 float_status="CORROBORATED", catalyst={"status":"ISSUER_EVENT"}, rvol_status="VERIFIED", quote_valid=True,
                 frozen_utc=iso(NOW), receipt_ids={"daily":55}, volume=1000000, rvol_20d=6,
                 float_shares=8000000)
        quotes = [sample(1, 0, 3.31), sample(2, 5, 3.2)]
        # Native receipts have no scanner rank. Never edit the original receipt.
        quotes[0]["first_complete"].pop("rank")
        rows = list(experiments(quotes, pair()+[daily], [e], "20261218"))
        self.assertTrue(any(r["lane"] == "SEQUENTIAL_SIM" and r["state"] == "FLAT"
                            and r["family"] == "BULL_FLAG" for r in rows), [r["state"] for r in rows])
        self.assertNotIn("rank", quotes[0]["first_complete"])
        result, = [r for r in rows if r["state"] == "CONFIRMED"]
        self.assertEqual(result["liquidity"], dict(spread=0.01, rvol=6, float_millions=8))
        e["rvol_20d"] = 4.99
        self.assertFalse(any(r["lane"] == "SEQUENTIAL_SIM"
                             for r in experiments(quotes, pair()+[daily], [e], "20261218")))

    def test_abcd_confirmation_then_one_share_stop(self):
        slow, fast = pair()
        closes = (317, 310, 300, 311, 320, 329, 326, 322, 319, 323, 328)
        structure = [(c-1, c+1, c-2, c, 1500 if i<6 else 500) for i,c in enumerate(closes)]
        structure.append((329,333,328,332,1600))
        execution = [(328,330,326,329,1000), (330,336,330,335,4500)]
        for rec, tail, count, step, offset in ((slow,structure,35,60,0), (fast,execution,90,10,10)):
            rec["requested_utc"] = rec["ended_utc"] = iso(NOW+10)
            bars = [(325,327,323,325,1000)] * (count-len(tail)) + tail
            rec["items"] = [dict(date=str(NOW+offset-i*step), ohlc=[n/100 for n in bar[:4]],
                                 received_utc=iso(NOW+10), volume=bar[4])
                            for i,bar in zip(range(count,0,-1),bars)]
        daily = dict(kind="daily",symbol="XYZ",con_id=42,request_id=55,state="COMPLETE",
                     ended_utc=iso(NOW),items=[dict(date="20261218",ohlc=[3,3,3,3])])
        e = dict(symbol="XYZ",con_id=42,request_id=1,review_ready=True, volume_status="TWS_CALIBRATED",
                 float_status="CORROBORATED", catalyst={"status":"ISSUER_EVENT"}, rvol_status="VERIFIED",quote_valid=True,
                 frozen_utc=iso(NOW+10),receipt_ids={"daily":55},volume=1000000,rvol_20d=6,
                 float_shares=8000000)
        q = sample(1,10,3.34)
        q["first_complete"].update(ask=3.36,last=3.35)
        rows = list(experiments([q,sample(2,20,3.1)],[slow,fast,daily],[e],"20261218"))
        abc, = [r for r in rows if r["lane"]=="SEQUENTIAL_SIM" and r["family"]=="ABCD"]
        self.assertTrue(any(r["lane"]=="E2_TRIGGER" and r["event_id"]==abc["event_id"] for r in rows))
        self.assertEqual((abc["state"],abc["shares"],abc["gross_cents"]),("FLAT",1,-26))

    def test_bad_direct_receipt_preserves_complete_stop_for_both_paths(self):
        daily = dict(kind="daily", symbol="XYZ", con_id=42, request_id=55, state="COMPLETE",
                     ended_utc=iso(NOW), items=[dict(date="20261218", ohlc=[3, 3, 3, 3])])
        facts = dict(symbol="XYZ", con_id=42, request_id=1, review_ready=True,
                     volume_status="TWS_CALIBRATED", float_status="CORROBORATED",
                     catalyst={"status":"ISSUER_EVENT"}, rvol_status="VERIFIED", quote_valid=True,
                     frozen_utc=iso(NOW), receipt_ids={"daily":55}, volume=1000000, rvol_20d=6,
                     float_shares=8000000)
        stop = sample(2, 5, 3.20)
        for bad in (dict(stop["first_complete"], bid_received_utc=iso(NOW)), {"bid": 3.20}):
            with self.subTest(bad=bad):
                quotes = [sample(1, 0, 3.31), dict(stop, direct_quote=bad)]
                rows = list(experiments(quotes, pair()+[daily], [facts], "20261218"))
                for lane, family in (("E3_DIRECT_SIM", "MANUAL"), ("SEQUENTIAL_SIM", "BULL_FLAG")):
                    trade, = [r for r in rows if r["lane"] == lane and r.get("family") == family]
                    self.assertEqual((trade["state"], trade["exit_id"], trade["exit_reason"]),
                                     ("FLAT", 2, "SAMPLED_STOP"))

    def test_direct_quote_independent_of_volume_and_stale_data(self):
        q = sample(1, 0, 3.31, None)
        q["direct_quote"] = q.pop("first_complete")
        rows = list(experiments([q], [], [], "20261218", ("XYZ",)))
        self.assertEqual(rows[0]["state"],"OPEN_NO_OBSERVED_EXIT")
        q["direct_quote"]["bid_received_utc"] = iso(NOW-3)
        rows = list(experiments([q], [], [], "20261218", ("XYZ",)))
        self.assertEqual(rows[0]["state"],"NO_FRESH_CENT_QUOTE")

    def test_late_history_is_historical_only(self):
        slow, fast = pair()
        fast["ended_utc"] = iso(NOW+12)
        rows = list(experiments([], [slow,fast], [], "20261218"))
        self.assertTrue(any(r["lane"]=="E2_HISTORICAL_ONLY" and r["state"]=="EVALUATED" for r in rows))
        self.assertFalse(any(r["lane"]=="SEQUENTIAL_SIM" for r in rows))

    def test_nested_rank_cannot_promote_unranked_or_invalid_sample(self):
        for rank in (None, True, 1.5, 0, 51):
            q = sample(1, 0, 3.31)
            q["rank"] = rank
            rows = list(experiments([q], [], [], "20261218", ("XYZ",)))
            self.assertEqual(rows[-1]["state"], "OUTSIDE_SCANNER")

    def test_trigger_without_quotes_survives_overlap(self):
        slow, fast = pair()
        rows = list(experiments([], [slow, fast, dict(fast, request_id=57)], [], "20261218",
                                capture_start=iso(NOW-20)))
        events = [r for r in rows if r["lane"]=="E2_TRIGGER" and r["family"]=="BULL_FLAG"]
        self.assertTrue(events)
        self.assertEqual(len({r["event_id"] for r in events}), 1)
        self.assertEqual(events[0]["trigger_cents"], 330)
        self.assertEqual(events[0]["bar_close_utc"], iso(NOW))
        self.assertFalse(any(r["execution_allowed"] for r in events))
        self.assertEqual(sum(r["source"]=="E2_HISTORICAL_ONLY" for r in events), 1)
        self.assertFalse(any(r["lane"]=="SEQUENTIAL_SIM" for r in rows))

        self.assertEqual(sum(r["source"]=="E2_SYMBOL" for r in events), 1)
        fast["ended_utc"] = iso(NOW+12)
        delayed = list(experiments([], [slow, fast], [], "20261218", capture_start=iso(NOW-20)))
        matches = [r for r in delayed if r["lane"] == "E2_TRIGGER"
                   and r["event_id"] == events[0]["event_id"]]
        self.assertEqual([r["source"] for r in matches], ["E2_HISTORICAL_ONLY"])

    def test_replay_finds_earlier_breakout_after_later_reversal(self):
        slow, fast = pair()
        for rec, step in ((slow,60),(fast,10)):
            rec["requested_utc"] = rec["ended_utc"] = iso(NOW+60)
            for b in rec["items"]:
                b["received_utc"] = iso(NOW+60)
            for t in range(NOW,NOW+60,step):
                rec["items"].append(dict(date=str(t), ohlc=(3.31,3.31,2.97,3.0),
                                         volume=100, received_utc=iso(NOW+60)))
        rows = list(experiments([], [slow,fast], [], "20261218", capture_start=iso(NOW-10)))
        signals = [r for r in rows if r["lane"]=="E2_TRIGGER" and r["family"]=="BULL_FLAG"]
        self.assertEqual([r["bar_close_utc"] for r in signals], [iso(NOW)])
        self.assertEqual(signals[0]["source"],"E2_HISTORICAL_ONLY")
        self.assertEqual(signals[0]["decision_utc"],iso(NOW+60))
        self.assertFalse(any(r["lane"]=="SEQUENTIAL_SIM" for r in rows))

    def test_micro_needs_prior_readiness_and_next_bar_volume(self):
        slow, fast = pair()
        slow["items"][-1].update(ohlc=(3.,3.30,3.,3.29),volume=6000)
        for rec in (slow,fast):
            rec["requested_utc"] = rec["ended_utc"] = iso(NOW+10)
            for b in rec["items"]:
                b["received_utc"] = iso(NOW+10)
        data = [(3.,3.08,2.98,3.05), (3.05,3.2,3.05,3.19), (3.19,3.30,3.18,3.29),
                (3.29,3.30,3.24,3.26), (3.27,3.28,3.25,3.26), (3.26,3.32,3.25,3.31)]
        for bar, ohlc in zip(slow["items"][-6:-1],data[:5]):
            bar["ohlc"] = ohlc
        for bar in slow["items"][:-6]:
            bar["ohlc"] = (3.,3.05,2.98,3.02)
        fast["items"] = [dict(date=str(NOW-50+10*i),ohlc=b,received_utc=iso(NOW+10),
                              volume=[1000,1000,1000,1000,900,2000][i]) for i,b in enumerate(data)]
        def events():
            return [r for r in experiments([], [slow,fast], [], "20261218")
                    if r["lane"]=="E2_TRIGGER" and r["family"]=="MICRO_PULLBACK"]
        self.assertEqual([(x["trigger_cents"],x["stop_cents"]) for x in events()], [(330,324)])
        daily = dict(kind="daily", symbol="XYZ", con_id=42, request_id=55, state="COMPLETE",
                     ended_utc=iso(NOW), items=[dict(date="20261218", ohlc=[3, 3, 3, 3])])
        e = dict(symbol="XYZ", con_id=42, request_id=1, review_ready=True,
                 volume_status="TWS_CALIBRATED", float_status="CORROBORATED",
                 catalyst={"status":"ISSUER_EVENT"}, rvol_status="VERIFIED", quote_valid=True,
                 frozen_utc=iso(NOW+10), receipt_ids={"daily":55}, volume=1000000,
                 rvol_20d=6, float_shares=8000000)
        quotes = [sample(1,10,3.31), sample(2,20,3.2)]
        def linked():
            return [r for r in experiments(quotes, [slow,fast,daily], [e], "20261218")
                    if r["lane"]=="SEQUENTIAL_SIM" and r.get("family")=="MICRO_PULLBACK"]
        self.assertFalse(linked())
        self.assertTrue(any(r.get("handoff") == "RISK_OFF" for r in events()))
        risk_rows = list(experiments(quotes, [slow, fast, daily], [e], "20261218"))
        self.assertTrue(any(r["lane"] == "E1_E2_E3_SHADOW" and r["state"] == "RISK_OFF"
                            and r["risk_off"] for r in risk_rows))
        slow["items"][-1]["volume"] = 1000
        trade, = linked()
        self.assertEqual((trade["event_id"],trade["state"]), (events()[0]["event_id"],"FLAT"))
        fast["items"][-1]["volume"] = 100
        self.assertFalse(linked())
        self.assertFalse(events())

    def test_trigger_report_links_only_matching_occurrences(self):
        import csv
        import json
        from src.strategies.ross_momentum.observation_reports import trigger_files

        rows = list(experiments([], pair(), [], "20261218", capture_start=iso(NOW-10)))
        event = next(r for r in rows if r["lane"]=="E2_TRIGGER" and r["family"]=="BULL_FLAG")
        def render(records):
            return trigger_files("".join(json.dumps(r)+"\n" for r in records))
        direct = dict(lane="E3_DIRECT_SIM", state="FLAT", event_id=event["event_id"])
        unlinked = render([event,direct])
        self.assertEqual(json.loads(unlinked["engine2_summary.json"])["linked_sim_count"],0)
        linked = render([event,dict(event,source="E1_E2_E3_SHADOW"),dict(direct,lane="SEQUENTIAL_SIM")])
        row, = csv.DictReader(linked["engine2_triggers.csv"].splitlines())
        self.assertEqual((row["sim_state"],row["family"]), ("FLAT","BULL_FLAG"))
        self.assertEqual(len(linked["engine2_triggers.jsonl"].splitlines()),2)
        self.assertEqual(json.loads(render([])["engine2_summary.json"])["trigger_count"],0)

    def test_overlapping_pairs_use_earliest_available_receipts(self):
        slow, fast = pair()
        earlier = dict(fast, request_id=57)
        fast["ended_utc"] = iso(NOW+2)
        broken = dict(slow, request_id=58, requested_utc="bad")
        old = dict(slow, request_id=59, requested_utc="2026-12-21T15:39:59+01:00")
        for order in ([fast, earlier], [earlier, fast]):
            rows = list(experiments([], [broken, old, slow, *order], [], "20261218",
                                    capture_start=iso(NOW-10)))
            self.assertTrue(any(r["state"] == "INVALID_HISTORY_CLOCK" for r in rows))
            for source in ("E2_SYMBOL", "E2_HISTORICAL_ONLY"):
                event, = [r for r in rows if r.get("source") == source and r["family"] == "BULL_FLAG"]
                self.assertEqual(event["history_ids"], [51, 57])
                self.assertEqual(event["decision_utc"], iso(NOW))

    def test_staggered_requests_allow_closed_ten_second_bar(self):
        slow, fast = pair()
        fast["requested_utc"] = fast["ended_utc"] = iso(NOW+11)
        for bar in fast["items"]:
            bar["received_utc"] = iso(NOW+11)
        fast["items"].append(dict(fast["items"][-1], date=str(NOW)))
        rows = list(experiments([], [slow, fast], [], "20261218", capture_start=iso(NOW)))
        coverage, = [r for r in rows if r["lane"] == "E2_COVERAGE"]
        self.assertEqual(coverage["evaluated_closes"], 1)

    def test_preclose_prices_wait_for_post_close_quote(self):
        daily = dict(kind="daily", symbol="XYZ", con_id=42, request_id=55, state="COMPLETE",
                     ended_utc=iso(NOW), items=[dict(date="20261218", ohlc=[3, 3, 3, 3])])
        quotes = [sample(1, 0, 3.29), sample(2, 1, 3.31), sample(3, 2, 3.31), sample(4, 5, 3.20)]
        quotes[0]["first_complete"]["ask_received_utc"] = iso(NOW-1)
        quotes[1]["first_complete"]["bid_received_utc"] = iso(NOW-1)
        facts = [dict(symbol="XYZ", con_id=42, request_id=i+1, review_ready=True,
                      volume_status="TWS_CALIBRATED", float_status="CORROBORATED",
                      catalyst={"status":"ISSUER_EVENT"}, rvol_status="VERIFIED", quote_valid=True,
                      frozen_utc=iso(NOW+i), receipt_ids={"daily":55}, volume=1000000,
                      rvol_20d=6, float_shares=8000000) for i in range(3)]
        rows = list(experiments(quotes, pair()+[daily], facts, "20261218"))
        trade, = [r for r in rows if r["lane"] == "SEQUENTIAL_SIM" and r["family"] == "BULL_FLAG"]
        event, = [r for r in rows if r["lane"] == "E2_TRIGGER"
                  and r["source"] == "E1_E2_E3_SHADOW" and r["event_id"] == trade["event_id"]]
        self.assertEqual((event["request_id"], trade["entry_id"], trade["exit_id"]), (1, 3, 4))

    def test_repeated_shadow_event_still_allows_later_ask_handoff(self):
        daily = dict(kind="daily", symbol="XYZ", con_id=42, request_id=55, state="COMPLETE",
                     ended_utc=iso(NOW), items=[dict(date="20261218", ohlc=[3, 3, 3, 3])])
        quotes = [sample(1, 0, 3.29), sample(2, 1, 3.31), sample(3, 2, 3.31), sample(4, 5, 3.20)]
        quotes[0]["first_complete"].update(ask=3.30, last=3.30)
        facts = [dict(symbol="XYZ", con_id=42, request_id=i+1, review_ready=True,
                      volume_status="TWS_CALIBRATED", float_status="CORROBORATED",
                      catalyst={"status":"ISSUER_EVENT"}, rvol_status="VERIFIED", quote_valid=True,
                      frozen_utc=iso(NOW+i), receipt_ids={"daily":55}, volume=1000000,
                      rvol_20d=6, float_shares=8000000) for i in range(3)]
        rows = list(experiments(quotes, pair()+[daily], facts, "20261218"))
        trade, = [r for r in rows if r["lane"] == "SEQUENTIAL_SIM" and r["family"] == "BULL_FLAG"]
        event, = [r for r in rows if r["lane"] == "E2_TRIGGER"
                  and r["source"] == "E1_E2_E3_SHADOW" and r["event_id"] == trade["event_id"]]
        self.assertEqual((event["request_id"], trade["entry_id"], trade["exit_id"]), (1, 2, 4))

    def test_historical_coverage_spans_later_window_and_excludes_disconnect(self):
        first, later = pair(), pair()
        for rec in later:
            rec["request_id"] += 2
            rec["requested_utc"] = rec["ended_utc"] = iso(NOW + 960)
            for item in rec["items"]:
                item["received_utc"] = iso(NOW + 960)
                item["date"] = str(int(item["date"]) + 960)
        bounds = [(iso(NOW-10), iso(NOW)), (iso(NOW+950), iso(NOW+960))]
        rows = list(experiments([], first + later, [], "20261218", capture_windows=iter(bounds)))
        coverage = [r for r in rows if r["lane"] == "E2_COVERAGE"]
        self.assertEqual([(r["slot_start_utc"], r["slot_end_utc"]) for r in coverage], bounds)
        self.assertEqual([r["evaluated_closes"] for r in coverage], [1, 1])
        self.assertEqual([r["bar_close_utc"] for r in rows if r.get("source") == "E2_HISTORICAL_ONLY"
                          and r["family"] == "BULL_FLAG"], [iso(NOW), iso(NOW+960)])
        # Current pair supplies a trigger in the blind gap. Neither the symbol
        # review nor the delayed-history fallback may emit it.
        gap = [(iso(NOW-10), iso(NOW-1)), (iso(NOW+1), iso(NOW+10))]
        for delay in (0, 12):
            first[1]["ended_utc"] = iso(NOW+delay)
            rows = list(experiments([], first, [], "20261218", capture_windows=gap))
            self.assertFalse(any(r["lane"] == "E2_TRIGGER" for r in rows))

    def test_reject_overlapping_capture_windows(self):
        bounds = [(iso(NOW-10), iso(NOW)), (iso(NOW-1), iso(NOW+20))]
        with self.assertRaises(ValueError):
            list(experiments([], pair(), [], "20261218", capture_windows=bounds))

    def test_reconnect_cannot_mix_history_pairs_or_reuse_old_chart_for_entry(self):
        slow, fast = pair()
        slow["connection_epoch"], fast["connection_epoch"] = 1, 2
        rows = list(experiments([], [slow, fast], [], "20261218"))
        self.assertTrue(any(r["state"] == "NO_COMPLETE_HISTORY_PAIR" for r in rows))
        fast["connection_epoch"] = 1
        q = sample(1, 1, 3.31)
        q["first_complete"]["connection_epoch"] = 2
        q["first_complete"]["connection_start_utc"] = iso(NOW-1)
        q["connection_epoch"] = 2
        daily = dict(kind="daily", symbol="XYZ", con_id=42, request_id=55, state="COMPLETE",
                     ended_utc=iso(NOW), items=[dict(date="20261218", ohlc=[3, 3, 3, 3])],
                     connection_epoch=2)
        daily["requested_utc"] = iso(NOW)
        daily["items"][0]["received_utc"] = iso(NOW)
        fact = dict(symbol="XYZ", con_id=42, request_id=1, review_ready=True,
                    volume_status="TWS_CALIBRATED", float_status="CORROBORATED",
                    catalyst={"status":"ISSUER_EVENT"}, rvol_status="VERIFIED", quote_valid=True,
                    frozen_utc=iso(NOW+1), receipt_ids={"daily":55}, volume=1000000,
                    rvol_20d=6, float_shares=8000000, connection_epoch=2)
        rows = list(experiments([q], [slow, fast, daily], [fact], "20261218"))
        self.assertTrue(any(r["state"] == "NO_PRIOR_HISTORY" for r in rows))
        self.assertFalse(any(r["lane"] == "SEQUENTIAL_SIM" for r in rows))

    def test_premarket_idle_bar_only_restarts_historical_coverage(self):
        history = pair()
        for rec in history:
            rec["requested_utc"] = rec["ended_utc"] = iso(NOW-7200)
            for item in rec["items"]:
                item["date"] = str(int(item["date"])-7200)
                item["received_utc"] = iso(NOW-7200)
        history[1]["items"][0]["volume"] = 0
        def run():
            return list(experiments([], history, [], "20261218", capture_start=iso(NOW-7210)))
        rows = run()
        result, = [r for r in rows if r["lane"] == "E2_COVERAGE"]
        self.assertEqual((result["evaluated_closes"], result["evaluated_after_idle_boundary"]), (1, 1))
        self.assertTrue(any(r["lane"] == "E2_HISTORICAL_ONLY" and
                            r.get("retained_bars", {}).get("10s") == 29 for r in rows))
        self.assertTrue(any(r["lane"] == "E2_SYMBOL" and r["state"] == "HISTORY_OR_REGISTRY_BLOCK"
                            for r in rows))
        self.assertFalse(any(r["lane"] == "SEQUENTIAL_SIM" for r in rows))
        history[1]["items"][-1]["volume"] = 0
        result, = [r for r in run() if r["lane"] == "E2_COVERAGE"]
        self.assertEqual(result["evaluated_closes"], 0)
        self.assertEqual(result["failure_reasons"], {"zero volume at 10s close": 1})

    def test_measure_delayed_historical_trigger_without_entry(self):
        slow, fast = pair()
        fast["ended_utc"] = iso(NOW+114.381)
        rows = list(experiments([], [slow, fast], [], "20261218", capture_start=iso(NOW-10)))
        event, = [r for r in rows if r.get("source") == "E2_HISTORICAL_ONLY" and r["family"] == "BULL_FLAG"]
        self.assertAlmostEqual(event["close_to_decision_seconds"], 114.381)
        self.assertFalse(event["execution_allowed"])
        self.assertFalse(any(r["lane"] == "SEQUENTIAL_SIM" for r in rows))

    def test_invalid_quote_types_cannot_authorize_entry_or_exit(self):
        from src.strategies.ross_momentum.observation_replay import usable
        for field, value in (("market_data_type", True), ("request_id", True),
                             ("last_trade_epoch", NOW + 0.9), ("ask", "Infinity")):
            row = sample(1, 0, 3.31)
            row["first_complete"][field] = value
            self.assertIsNone(usable(row))
            row["direct_quote"] = row["first_complete"]
            self.assertIsNone(usable(row, direct=True))
