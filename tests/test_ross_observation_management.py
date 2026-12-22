"""One-share direct and sequential management on sampled SIM quotes."""
from datetime import datetime, timezone
from unittest import TestCase

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.observation_management import compare_exits, manage
from src.strategies.ross_momentum.three_engine_replay import Plan


STOCK = CandidateIdentity("XYZ", con_id=42, currency="USD")
NOW = 1797864000


def quote(seconds, bid, request=None):
    at = datetime.fromtimestamp(NOW+seconds, timezone.utc)
    return (at, bid, bid+1, dict(
        symbol="XYZ", con_id=42, request_id=seconds+1 if request is None else request,
        frozen_utc=at.isoformat(), bid_received_utc=at.isoformat(),
        ask_received_utc=at.isoformat(), last_trade_epoch=NOW+seconds))


class ManagementTest(TestCase):
    def test_break_even_then_ratchet_and_exit_at_observed_bid(self):
        result = manage(STOCK, [quote(0,999), quote(10,1010), quote(20,1025),
                                quote(30,1022), quote(40,1013), quote(50,985)])
        self.assertEqual(result["state"], "FLAT")
        self.assertEqual(result["exit_reason"], "TRAILING_STOP")
        self.assertEqual(result["gross_cents"], 13)
        self.assertEqual([e["stop_cents"] for e in result["stop_events"]], [990,1000,1015,1015])
        self.assertEqual(result["exit_id"], 41)

    def test_original_stop_precedes_trail_and_timeout_on_gap(self):
        result = manage(STOCK, [quote(0,999), quote(5,1015), quote(120,975)])
        self.assertEqual((result["exit_reason"],result["gross_cents"]), ("SAMPLED_STOP",-25))

    def test_sequential_risk_uses_setup_stop_and_actual_ask(self):
        plan = Plan(STOCK, "signal", frozenset({"automatic"}), NOW, NOW+10,
                    998, 975, 1005, 1, family="ABCD")
        result = manage(STOCK, [quote(0,999),quote(2,1024),quote(3,999),quote(4,1025)],plan)
        self.assertEqual(result["family"], "ABCD")
        self.assertEqual(result["initial_risk_cents"],25)
        self.assertEqual(result["active_stop_cents"],1000)
        self.assertEqual(result["state"], "OPEN_NO_OBSERVED_EXIT")
        self.assertNotIn("gross_cents",result)

    def test_replayed_wrong_contract_stale_and_out_of_order_bids(self):
        foreign = quote(2,1400)
        foreign[3]["con_id"] = 100
        stale = quote(5,1400)
        stale[3]["last_trade_epoch"] = NOW
        quotes = [quote(0,999),foreign,stale,quote(10,1001),quote(6,980),
                  quote(20,1400,11),quote(30,1005),quote(120,1012)]
        result = manage(STOCK,quotes)
        self.assertEqual(result["exit_reason"], "TEST_TIMEOUT")
        self.assertEqual(result["active_stop_cents"],990)
        self.assertEqual(manage(STOCK,[foreign])["state"],"ENTRY_BLOCKED")

    def test_block_wrong_plan_and_price_at_trigger(self):
        other = CandidateIdentity("XYZ", con_id=43, currency="USD")
        for contract, trigger in ((other,998), (STOCK,1000)):
            plan = Plan(contract, "signal", frozenset({"automatic"}), NOW, NOW+10,
                        trigger, 975, 1005, 1, family="ABCD")
            self.assertEqual(manage(STOCK,[quote(0,999)],plan)["state"],"ENTRY_BLOCKED")

    def test_entry_spread_cannot_already_breach_the_stop(self):
        plan = Plan(STOCK, "signal", frozenset({"automatic"}), NOW, NOW+10,
                    998, 975, 1005, 1, family="ABCD")
        for setup, stop in ((None, 990), (plan, 975)):
            for bid in (stop-1, stop, stop+1):
                at, _, ask, receipt = quote(0, 999)
                with self.subTest(stop=stop, bid=bid):
                    result = manage(STOCK, [(at, bid, ask, receipt)], setup)
                    if bid <= stop:
                        self.assertEqual(result["state"], "ENTRY_BLOCKED")
                        self.assertEqual(result["issue"], "INVALID_ENTRY_PROTECTION")
                    else:
                        self.assertEqual(result["state"], "OPEN_NO_OBSERVED_EXIT")

    def test_corrupt_price_or_malformed_sample_cannot_trigger_exit(self):
        bad = quote(1, 975)
        bad[3].update(bid=10.01, ask=10.02)
        self.assertEqual(manage(STOCK, [bad])["state"], "ENTRY_BLOCKED")
        self.assertEqual(manage(STOCK, [None])["state"], "ENTRY_BLOCKED")
        valid = quote(3, 988)
        valid[3].update(bid=9.88, ask=9.89)
        result = manage(STOCK, [quote(0, 999), bad, (), valid])
        self.assertEqual((result["exit_id"], result["gross_cents"]), (4, -12))

    def test_repeated_gap_records_one_fill_against_the_winning_stop(self):
        for bid, reason, trigger, shortfall in (
            (975, "SAMPLED_STOP", 990, 15),
            (990, "SAMPLED_STOP", 990, 0),
            (998, "TRAILING_STOP", 1005, 7),
            (1006, "TEST_TIMEOUT", None, None),
        ):
            with self.subTest(bid=bid):
                gap = quote(120, bid)
                result = manage(STOCK, [quote(0, 999), quote(5, 1015), gap, gap, quote(122, 950)])
                self.assertEqual((result["exit_reason"], result["gross_cents"]), (reason, bid-1000))
                self.assertEqual((result["exit_stop_cents"], result["stop_shortfall_cents"]),
                                 (trigger, shortfall))
                self.assertEqual([e["kind"] for e in result["stop_events"]],
                                 ["INITIAL", "TRAIL_RAISED", reason])
                final = result["stop_events"][-1]
                self.assertEqual((final["stop_cents"], final["active_stop_cents"]), (trigger, 1005))

    def test_fractional_future_trade_epoch_cannot_be_truncated_into_a_stop(self):
        invalid = quote(1, 970)
        invalid[3]["last_trade_epoch"] = NOW + 1.5
        result = manage(STOCK, [quote(0, 999), invalid, quote(2, 989)])
        self.assertEqual((result["exit_id"], result["gross_cents"]), (3, -11))

    def test_stop_gap_measures_only_accepted_receipts_and_stops_at_fill(self):
        stale = quote(5, 960)
        stale[3]["last_trade_epoch"] = NOW
        last = quote(14, 975)
        result = manage(STOCK, [quote(0, 999), stale, quote(10, 1001),
                                quote(12, 980, request=11), last, quote(90, 960)])
        self.assertEqual(result["valid_observations"], 3)
        self.assertEqual(result["missing_observation_seconds"], 12)
        self.assertEqual(result["max_observation_gap_s"], 10)
        self.assertEqual(result["exit_observation_gap_s"], 4)
        self.assertEqual(result["missing_seconds_before_exit"], 3)
        self.assertEqual(result["last_observed_utc"], last[0].isoformat())
        self.assertEqual(result["bid_cents"], 975)

    def test_open_trade_does_not_infer_exit_or_coverage_after_last_bid(self):
        plan = Plan(STOCK, "signal", frozenset({"automatic"}), NOW, NOW+10,
                    998, 975, 1005, 1, family="ABCD")
        for path, missing in (([quote(0, 999)], 0),
                              ([quote(0, 999), quote(1, 999), quote(4, 999)], 2)):
            result = manage(STOCK, path, plan)
            self.assertEqual(result["state"], "OPEN_NO_OBSERVED_EXIT")
            self.assertEqual(result["valid_observations"], len(path))
            self.assertEqual(result["missing_observation_seconds"], missing)
            self.assertEqual(result["last_observed_utc"], path[-1][0].isoformat())
            self.assertNotIn("exit_observation_gap_s", result)

    def connected(self, second, bid, epoch, start, request=1):
        tick = quote(second, bid, request)
        tick[3].update(connection_epoch=epoch,
                       connection_start_utc=quote(start, bid)[0].isoformat())
        return tick

    def test_reconnect_keeps_trail_and_accepts_reused_request_id(self):
        rows = [self.connected(0, 999, 11, 0), self.connected(1, 1015, 11, 0, 2),
                self.connected(200, 998, 12, 199)]
        result = manage(STOCK, rows)
        self.assertEqual((result["exit_reason"], result["exit_stop_cents"]), ("TRAILING_STOP", 1005))
        self.assertEqual(result["bid_cents"], 998)
        self.assertTrue(result["exit_on_reconnect"])
        self.assertEqual(result["missing_seconds_before_exit"], 198)
        self.assertEqual(result["reconnect_count"], 1)
        self.assertTrue(result["exit_after_reconnect"])

    def test_stale_connection_fields_cannot_consume_first_recovered_bid(self):
        for field in ("bid_received_utc", "ask_received_utc", "last_trade_epoch_received_utc",
                      "last_trade_epoch"):
            stale = self.connected(10, 970, 21, 10)
            stale[3][field] = NOW+9 if field == "last_trade_epoch" else quote(9, 970)[0].isoformat()
            result = manage(STOCK, [self.connected(0, 999, 20, 0), stale,
                                    self.connected(11, 989, 21, 10)])
            self.assertEqual(result["bid_cents"], 989)
            self.assertTrue(result["exit_after_reconnect"])
            self.assertEqual(result["valid_observations"], 2)

    def test_replayed_old_epoch_and_untagged_quotes_cannot_exit(self):
        for invalid in (0, -1, True, "10", None):
            self.assertEqual(manage(STOCK, [self.connected(0, 999, invalid, 0)])["state"],
                             "ENTRY_BLOCKED")
        result = manage(STOCK, [self.connected(0, 999, 10, 0), self.connected(10, 999, 11, 10),
                                self.connected(11, 970, 10, 0, 2), quote(12, 950),
                                self.connected(13, 988, 11, 10, 2)])
        self.assertEqual((result["reconnect_count"], result["bid_cents"]), (1, 988))
        self.assertEqual(result["last_connection_epoch"], 11)
        self.assertEqual(result["valid_observations"], 3)
        self.assertTrue(result["exit_after_reconnect"])
        self.assertFalse(result["exit_on_reconnect"])

    def test_incomplete_or_moving_connection_cannot_sell(self):
        for field in ("connection_epoch", "connection_start_utc"):
            partial = self.connected(5, 970, 11, 5)
            del partial[3][field]
            self.assertEqual(manage(STOCK, [partial])["state"], "ENTRY_BLOCKED")
            result = manage(STOCK, [self.connected(0, 999, 10, 0), partial,
                                    self.connected(6, 985, 11, 5)])
            self.assertEqual((result["bid_cents"], result["reconnect_count"]), (985, 1))

    def test_overlapping_reconnect_and_start_drift_do_not_consume_request(self):
        result = manage(STOCK, [
            self.connected(0, 999, 10, 0),
            self.connected(2, 1015, 10, 0, 2),
            self.connected(3, 970, 10, 1, 3),
            self.connected(4, 970, 11, 1),
            self.connected(5, 998, 11, 5)])
        self.assertEqual((result["bid_cents"], result["reconnect_count"]), (998, 1))
        self.assertEqual(result["exit_reason"], "TRAILING_STOP")
        self.assertEqual(result["valid_observations"], 3)

    def test_previous_subscription_cannot_close_recovered_trade(self):
        # The market quote itself is current but the subscription predates
        # the new feed, or a callback predates this subscription.
        for change in (dict(requested_utc=quote(8, 970)[0].isoformat()),
                       dict(requested_utc=quote(11, 970)[0].isoformat()),
                       dict(bid_received_utc=quote(9, 970)[0].isoformat()),
                       dict(ask_received_utc=quote(9, 970)[0].isoformat()),
                       dict(last_trade_epoch_received_utc=quote(9, 970)[0].isoformat()),
                       dict(market_data_type_received_utc=quote(9, 970)[0].isoformat()),
                       dict(market_data_type_received_utc=quote(11, 970)[0].isoformat())):
            with self.subTest(change=change):
                bad = self.connected(10, 970, 21, 9)
                bad[3].update(requested_utc=bad[0].isoformat(), market_data_type=1,
                              market_data_type_received_utc=bad[0].isoformat(),
                              last_trade_epoch_received_utc=bad[0].isoformat())
                bad[3].update(change)
                good = self.connected(11, 998, 21, 9)
                good[3].update(requested_utc=bad[0].isoformat(), market_data_type=1,
                               market_data_type_received_utc=bad[0].isoformat(),
                               last_trade_epoch_received_utc=good[0].isoformat())
                result = manage(STOCK, [self.connected(0, 999, 20, 0),
                                        self.connected(1, 1015, 20, 0, 2), bad, good])
                self.assertEqual((result["exit_reason"], result["bid_cents"]), ("TRAILING_STOP", 998))
                self.assertEqual((result["reconnect_count"], result["valid_observations"]), (1, 3))
                self.assertTrue(result["exit_after_reconnect"])

    def test_trade_callback_cannot_precede_trade_or_authorize_delayed_feed(self):
        for change in (dict(last_trade_epoch_received_utc=quote(9, 970)[0].isoformat()),
                       dict(market_data_type=3), dict(market_data_type=True), dict(request_id=0)):
            with self.subTest(change=change):
                bad = self.connected(10, 970, 21, 9)
                bad[3].update(change)
                result = manage(STOCK, [self.connected(0, 999, 20, 0), bad, self.connected(11, 985, 21, 9)])
                self.assertEqual(result["bid_cents"], 985)

    def subscribed(self, second, bid, stream, requested, request, epoch=11, start=0):
        row = self.connected(second, bid, epoch, start, request)
        row[3].update(stream_id=stream, requested_utc=quote(requested, bid)[0].isoformat())
        return row

    def test_late_retired_stream_cannot_hit_stop_or_consume_valid_request(self):
        entry = self.subscribed(0, 999, "100001", 0, 1)
        raised = self.subscribed(3, 1015, 100002, 2, 2)
        for stream, requested in (("100001", 0), (100002, 4), ("100003", 1),
                                  (True, 4), ("0100003", 4), (0, 4), (None, 4)):
            with self.subTest(stream=stream, requested=requested):
                stale = self.subscribed(5, 970, stream, requested, 3)
                if stream is None:
                    del stale[3]["stream_id"]
                good = self.subscribed(6, 998, "100002", 2, 3)
                outcome = manage(STOCK, [entry, raised, stale, good])
                self.assertEqual((outcome["exit_reason"], outcome["bid_cents"]),
                                 ("TRAILING_STOP", 998))
                self.assertEqual(outcome["valid_observations"], 3)

    def test_stream_id_resets_only_after_reconnect(self):
        entry = self.subscribed(0, 999, 100009, 0, 1)
        recovered = self.subscribed(5, 1015, "100001", 4, 1, epoch=12, start=4)
        stale = self.subscribed(6, 970, 100001, 5, 2, epoch=12, start=4)
        good = self.subscribed(7, 998, 100001, 4, 2, epoch=12, start=4)
        result = manage(STOCK, [entry, recovered, stale, good])
        self.assertEqual((result["reconnect_count"], result["bid_cents"]), (1, 998))

    def test_receipt_faults_cannot_start_or_close_a_comparison(self):
        for fields in ({"broker_error": 354}, {"feed_conflict": True}, {"feed_conflict": "True"},
                       {"market_data_type_received_utc": quote(1, 970)[0].isoformat()}):
            with self.subTest(fields=fields):
                invalid = quote(1, 970)
                invalid[3].update(fields)
                self.assertEqual(compare_exits(STOCK, [invalid])["state"], "ENTRY_BLOCKED")
                good = quote(2, 985, request=2)
                good[3]["feed_conflict"] = "False"
                result = compare_exits(STOCK, [quote(0, 999), invalid, good])
                self.assertEqual(result["state"], "GAPPED")
                for row in result["outcomes"].values():
                    self.assertEqual((row["bid_cents"], row["missing_observation_seconds"]), (985, 1))
                    self.assertNotIn("observed_mfe_r", row)

    def test_reconnect_cannot_drop_provenance_or_consume_first_recovered_id(self):
        def timed(second, bid, epoch, start):
            tick = self.subscribed(second, bid, 100001, start, 1, epoch=epoch, start=start)
            tick[3].update(market_data_type=1, market_data_type_received_utc=tick[0].isoformat(),
                           last_trade_epoch_received_utc=tick[0].isoformat())
            return tick
        for field in ("market_data_type", "market_data_type_received_utc", "last_trade_epoch_received_utc"):
            with self.subTest(field=field):
                partial = timed(1, 970, 12, 1)
                del partial[3][field]
                result = compare_exits(STOCK, [timed(0, 999, 11, 0), partial, timed(2, 989, 12, 1)])
                self.assertEqual(result["state"], "GAPPED")
                for row in result["outcomes"].values():
                    self.assertEqual((row["bid_cents"], row["reconnect_count"]), (989, 1))
                    self.assertTrue(row["exit_after_reconnect"])

    def test_stream_id_alone_cannot_authorize_entry(self):
        tick = self.connected(0, 999, 11, 0)
        tick[3]["stream_id"] = 100001
        self.assertEqual(manage(STOCK, [tick])["state"], "ENTRY_BLOCKED")

    def test_matched_exits_are_independent_and_fill_only_at_observed_bids(self):
        path = [quote(0, 999), quote(1, 1018), quote(2, 1007), quote(3, 998), quote(4, 1023)]
        result = compare_exits(STOCK, iter(path))
        self.assertEqual(result["state"], "MATCHED")
        self.assertFalse(result["execution_allowed"])
        rows = result["outcomes"]
        for mode, reason, gross in (("FIXED_2R", "TARGET_2R", 23),
                                    ("BREAKEVEN_2R", "BREAKEVEN_STOP", -2),
                                    ("TRAIL_1R", "TRAILING_STOP", 7)):
            row = rows[mode]
            self.assertFalse(row["execution_allowed"])
            self.assertEqual((row["entry_id"], row["ask_cents"], row["initial_risk_cents"]), (1, 1000, 10))
            self.assertEqual((row["exit_reason"], row["gross_r"]), (reason, gross/10))
        self.assertEqual(rows["BREAKEVEN_2R"]["stop_shortfall_cents"], 2)
        self.assertEqual(rows["TRAIL_1R"]["stop_events"], manage(STOCK, path)["stop_events"])

    def test_matched_setup_uses_fill_and_stop_without_synthetic_close(self):
        plan = Plan(STOCK, "signal", frozenset({"automatic"}), NOW, NOW+10,
                    998, 975, 1005, 1, family="ABCD")
        comparison = compare_exits(STOCK, [quote(0, 999), quote(1, 1024), quote(2, 999),
                                           quote(3, 1050)], plan)
        self.assertEqual(comparison["state"], "INCOMPLETE")
        self.assertFalse(comparison["coverage_gap"])
        rows = comparison["outcomes"]
        self.assertNotIn("gross_r", rows["TRAIL_1R"])
        for mode in ("FIXED_2R", "BREAKEVEN_2R"):
            self.assertEqual((rows[mode]["target_cents"], rows[mode]["gross_r"]), (1050, 2))

    def test_comparison_gap_preserves_original_stop_and_timeout(self):
        self.assertEqual(compare_exits(STOCK, [])["state"], "ENTRY_BLOCKED")
        recovered = self.connected(2, 975, 12, 2)
        comparison = compare_exits(STOCK, [self.connected(0, 999, 11, 0),
                                           self.connected(1, 1010, 11, 0, 2), recovered])
        self.assertEqual(comparison["state"], "GAPPED")
        for row in comparison["outcomes"].values():
            self.assertEqual((row["exit_reason"], row["gross_r"]), ("SAMPLED_STOP", -2.5))
        stale = quote(1, 1030)
        stale[3]["con_id"] = 45
        result = compare_exits(STOCK, [quote(0, 999), stale, quote(120, 1030)])
        self.assertTrue(result["coverage_gap"])
        for row in result["outcomes"].values():
            self.assertEqual(row["exit_reason"], "TEST_TIMEOUT")
            self.assertEqual(row["missing_observation_seconds"], 119)

    def test_compare_explains_entry_spread_and_stop_without_counting_a_fill(self):
        at, _, ask, receipt = quote(0, 999)
        for bid, reason in ((990, "BID_AT_STOP"), (989, "BID_BELOW_STOP")):
            comparison = compare_exits(STOCK, [(at, bid, ask, receipt)])
            self.assertEqual(comparison["state"], "ENTRY_BLOCKED")
            for row in comparison["outcomes"].values():
                self.assertEqual(row["protection_reason"], reason)
                self.assertEqual(row["initial_risk_cents"], 10)
                self.assertEqual(row["spread_cents"], 1000-bid)
                self.assertEqual(row["spread_r"], (1000-bid)/10)
                self.assertEqual(row["bid_stop_buffer_cents"], bid-990)
                self.assertNotIn("entry_id", row)
                self.assertNotIn("observed_mae_r", row)

    def test_bid_excursions_end_at_each_exit_and_include_entry_spread(self):
        invalid = quote(2, 2000, 45)
        invalid[3]["con_id"] = 100
        path = [quote(0, 999), quote(1, 1018), invalid, quote(2, 1007),
                quote(3, 998), quote(4, 1023), quote(5, 900)]
        rows = compare_exits(STOCK, path)["outcomes"]
        for mode, mfe, mae in (("TRAIL_1R", 1.8, 0.1), ("BREAKEVEN_2R", 1.8, 0.2),
                               ("FIXED_2R", 2.3, 0.2)):
            self.assertEqual((rows[mode]["observed_mfe_r"], rows[mode]["observed_mae_r"]), (mfe, mae))
        stopped = compare_exits(STOCK, [quote(0, 999), quote(1, 975)])
        for row in stopped["outcomes"].values():
            self.assertEqual((row["observed_mfe_r"], row["observed_mae_r"]), (0, 2.5))

    def test_partial_or_gapped_comparisons_have_no_matched_excursions(self):
        for path in ([quote(0, 999), quote(1, 1022)], [quote(0, 999), quote(2, 985)]):
            for row in compare_exits(STOCK, path)["outcomes"].values():
                self.assertNotIn("observed_mae_r", row)
                self.assertNotIn("observed_mfe_r", row)
