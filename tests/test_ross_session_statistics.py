from datetime import datetime, timezone, timedelta
from unittest import TestCase
from src.strategies.ross_momentum.focus_activity import acceleration, paired_valid
from src.strategies.ross_momentum.volume_review import compare_phase_history
from tools.ross.review_sessions import aggregate, review
from zipfile import ZipFile
from pathlib import Path
from tempfile import TemporaryDirectory
import json, hashlib


def at(t):
    return datetime.fromtimestamp(t, timezone.utc)


class Statistics(TestCase):
    def test_acceleration(self):
        rows = {n: (at(n + 5), 1 if n < 30 else 2) for n in range(0, 60, 5)}
        self.assertEqual(acceleration(rows, at(60))["ratio"], 2)
        self.assertIsNone(acceleration(rows, at(59)))
        rows[10] = (at(61), 1)
        self.assertIsNone(acceleration(rows, at(60)))
        del rows[10]
        self.assertIsNone(acceleration(rows, at(60)))
        rows = {n: (at(n + 5), 0) for n in range(0, 60, 5)}
        self.assertIsNone(acceleration(rows, at(60))["ratio"])

    def test_pair_must_match_callback(self):
        iso = lambda t: at(t).isoformat()
        row = dict(
            symbol="AA",
            con_id="5",
            stream_id="6",
            market_data_type="1",
            requested_utc=iso(1),
            market_data_type_received_utc=iso(2),
            primary_bid="1",
            primary_ask="2",
            primary_bid_received_utc=iso(3),
            primary_ask_received_utc=iso(3),
            bid_received_utc=iso(7),
            ask_received_utc=iso(7),
            bid="1.1",
            ask="1.2",
            book_request_id="99",
            book_market_utc=iso(6),
            bid_size="20",
            ask_size="22",
        )
        event = dict(
            id=99,
            epoch=11,
            stream=6,
            symbol="AA",
            con_id=5,
            sent=iso(4),
            received=iso(7),
            second=6,
            bid="1.1",
            ask="1.2",
            bid_size="20",
            ask_size="22",
        )
        index = {("AA", 5, 6, iso(1), iso(7)): event}
        self.assertTrue(paired_valid(row, index, at(8), 11))
        for change in (
            dict(bid="1.3"),
            dict(book_request_id="1"),
            dict(primary_ask_received_utc=iso(7)),
        ):
            self.assertFalse(paired_valid(dict(row, **change), index, at(8), 11))
        self.assertFalse(paired_valid(row, index, at(9), 11))
        self.assertFalse(paired_valid(row, index, at(8), 12))

    def test_calendar_and_phase(self):
        dates = [(datetime(2026, 10, 1) + timedelta(days=n)).date() for n in range(40)]
        days = [d for d in dates if d.weekday() < 5][:21]
        data = [
            dict(
                day=str(d),
                phase="RTH",
                evidence_class="NATURAL_READ_ONLY",
                mode="READ_ONLY",
                volume=dict(
                    clock_basis="NOMINAL_NY_1600",
                    points=[
                        dict(
                            symbol="A",
                            con_id=1,
                            phase_volume="10" if d != days[-1] else "50",
                            closed_minutes=45,
                        )
                    ]
                ),
            )
            for d in days
        ]
        point = data[-1]["volume"]["points"][0]
        point["prior_dates"] = [d.strftime("%Y%m%d") for d in days[:-1]]
        compare_phase_history(data)
        self.assertEqual(point["matched_phase_ratio"], "5")
        data[0]["phase"] = "AH"
        compare_phase_history(data)
        self.assertIsNone(point["matched_phase_ratio"])

    def test_phase_history_rejects_sim_and_mismatched_ah_clock(self):
        dates = [f"202610{i:02}" for i in range(1, 21)]
        prior = [
            dict(
                day=f"{day[:4]}-{day[4:6]}-{day[6:]}",
                phase="AH",
                evidence_class="NATURAL_READ_ONLY",
                mode="READ_ONLY",
                volume=dict(
                    clock_basis="NOMINAL_NY_1600",
                    points=[dict(symbol="A", con_id=1, phase_volume="10", closed_minutes=15)],
                ),
            )
            for day in dates
        ]
        current = dict(
            day="2026-10-21",
            phase="AH",
            evidence_class="NATURAL_READ_ONLY",
            mode="READ_ONLY",
            volume=dict(
                clock_basis="NOMINAL_NY_1300",
                points=[dict(
                    symbol="A", con_id=1, phase_volume="50", closed_minutes=15,
                    prior_dates=dates,
                )],
            ),
        )
        compare_phase_history([*prior, current])
        self.assertIsNone(current["volume"]["points"][0]["matched_phase_ratio"])
        current["volume"]["clock_basis"] = "NOMINAL_NY_1600"
        # Both samples end at 16:15 NY, but only the 16:00 start is comparable.
        point = current["volume"]["points"][0]
        compare_phase_history([*prior, current])
        self.assertEqual(point["matched_phase_ratio"], "5")
        early = dict(prior[0], volume=dict(
            clock_basis="NOMINAL_NY_1300",
            points=[dict(symbol="A", con_id=1, phase_volume="190", closed_minutes=195)],
        ))
        compare_phase_history([early, *prior[1:], current])
        self.assertIsNone(point["matched_phase_ratio"])
        self.assertEqual(point["missing_phase_dates"], dates[:1])
        self.assertEqual(point["prior_minutes_available"], 19)
        for rows in ([early, *prior, current], [current, *reversed(prior), early]):
            compare_phase_history(rows)
            self.assertEqual(point["matched_phase_ratio"], "5")
            self.assertEqual(point["conflicting_phase_dates"], [])
        # On this date 16:15 New York is 20:15 UTC.
        point["through_utc"] = "2026-10-21T20:15:00+00:00"
        compare_phase_history([*prior, current])
        self.assertEqual(point["matched_phase_ratio"], "5")
        for invalid in ("2026-10-21T20:16:00Z", "2026-10-20T20:15:00Z",
                        "2026-10-21T20:15:00.100Z", "2026-10-21T20:15:00"):
            point["through_utc"] = invalid
            compare_phase_history([*prior, current])
            self.assertIsNone(point["matched_phase_ratio"])
            self.assertEqual(point["prior_minutes_available"], 0)
        point.pop("through_utc")
        prior[0]["evidence_class"] = "SYNTHETIC"
        prior[0]["mode"] = "SIM"
        compare_phase_history([*prior, current])
        self.assertIsNone(current["volume"]["points"][0]["matched_phase_ratio"])

    def test_bundles_and_duplicate_days(self):
        with TemporaryDirectory() as temp:
            paths = []
            for i in range(2):
                path = Path(temp) / f"{i}.zip"
                t = datetime(2026, 12, 21 + i, 22, tzinfo=timezone.utc)
                with ZipFile(path, "w") as z:
                    z.writestr(
                        "metadata.json",
                        json.dumps(
                            dict(
                                execution_allowed=False,
                                ny_date=str(t.date()),
                                phase="CLOSED",
                                collector_version="7.0",
                                capture_start_utc=t.isoformat(),
                                capture_end_utc=(t + timedelta(seconds=1)).isoformat(),
                                recorded_seconds=1,
                            )
                        ),
                    )
                    z.writestr("heartbeat.csv", "time_utc\n" + t.isoformat() + "\n")
                    z.writestr("seconds.csv", "rank\n")
                paths.append(path)
            bundle = Path(temp) / "bundle.zip"
            with ZipFile(bundle, "w") as z:
                z.write(paths[0], paths[0].name)
                z.writestr(
                    "coverage.json",
                    json.dumps(
                        dict(
                            files=[
                                dict(
                                    name=paths[0].name,
                                    sha256=hashlib.sha256(paths[0].read_bytes()).hexdigest(),
                                )
                            ]
                        )
                    ),
                )
            result = review(paths + [bundle])
            self.assertEqual(len(result["daily"]), 2)
            self.assertEqual(result["cumulative"][0]["seconds"], 2)
            self.assertIsNone(result["cumulative"][0]["joint_rate"])

    def test_weight(self):
        r = [
            dict(
                day="ALL",
                phase="AH",
                build="7.3",
                seconds=1,
                liquidity=dict(clock=dict(rows=n, joint=1), metrics={}),
            )
            for n in (1, 9)
        ]
        self.assertEqual(aggregate(r)[0]["joint_rate"], 0.2)

    def test_primary_and_ranking_denominators(self):
        inputs = [
            dict(
                day="ALL",
                phase="AH",
                build="7.3",
                seconds=1,
                liquidity=dict(
                    clock=dict(rows=5, joint=2),
                    metrics=dict(primary_joint=1, paired_with_trade=1, ranked_live=3, ranked_rows=50),
                ),
            ),
            dict(
                day="ALL",
                phase="AH",
                build="7.3",
                seconds=1,
                liquidity=dict(
                    clock=dict(rows=5, joint=1),
                    metrics=dict(primary_joint=0, paired_with_trade=1, ranked_live=2, ranked_rows=40),
                ),
            ),
        ]
        row = aggregate(inputs)[0]
        self.assertEqual(row["primary_joint_rate"], 0.1)
        self.assertEqual(row["joint_gain_points"], 20)
        self.assertEqual(row["ranked_live_rate"], 5 / 90)


def test_pair_rotation_scoped_and_single_hop():
    from src.strategies.ross_momentum.focus_activity import rotate_pairs

    first = dict(run="a", phase="PRE", connection_epoch=1, ny_date="2026-12-23",
                 collector_build="7.5-pulse", execution_allowed=False, quote_events_dropped=0,
                 end_reason="ROTATE", capture_start_utc=at(0).isoformat(),
                 capture_end_utc=at(900).isoformat())
    second = dict(first, capture_start_utc=at(900.01).isoformat(),
                  capture_end_utc=at(1800).isoformat())
    k = ("ABC", 3, 4, at(10).isoformat(), at(899.95).isoformat())
    stale = (*k[:-1], at(897).isoformat())
    receipt = dict(received=k[-1])
    state = {}
    rotate_pairs({k:receipt, stale:receipt}, first, state)
    index = {}
    assert rotate_pairs(index, second, state) == {k}
    assert index == {k:receipt}
    assert not state["tail"]
    for change in (dict(run="b"), dict(phase="RTH"), dict(connection_epoch=2),
                   dict(quote_events_dropped=1), dict(capture_start_utc=at(901).isoformat())):
        rotate_pairs({k:receipt}, first, state)
        assert not rotate_pairs({}, dict(second, **change), state)
    rotate_pairs({k:receipt}, first, state)
    conflict = {k:receipt}
    assert not rotate_pairs(conflict, second, state)
    assert conflict[k] is None


def test_extended_volume_and_pending_exit_stay_separate_from_verified_results():
    segment = dict(phase="PRE", build="7.6-pulse", seconds=900,
                   liquidity=dict(clock=dict(rows=1, joint=0), metrics={}),
                   volume=dict(points=[dict(rvol=None, phase_over_full_day_adv20="0.2"),
                                       dict(rvol=None, matched_phase_ratio="1.1")]),
                   natural=dict(events=[
                       dict(timing_checks={"NO_VALID_PRINT": 12}),
                       dict(timing_checks={"NO_VALID_PRINT": 1}, timed_handoff={})]),
                   exits=dict(comparisons=[dict(
                       protection_review="EXIT_REQUESTED",
                       protective_signal=dict(recovery_state="AWAITING_VERIFIED_RECEIPT",
                                              fill_inferred=False, seconds_before_sampled_exit=None))]))
    row = aggregate([segment])[0]
    assert row["extended_phase_adv20_observations"] == row["matched_phase_observations"] == 1
    assert row["extended_phase_without_matched_history"] == 1
    assert row["timing_reviewed"] == 2
    assert row["research_handoffs"] == row["blocked_with_missing_print"] == 1
    assert row["protective_without_sampled_exit"] == row["protective_awaiting_receipt_at_signal"] == 1
    assert row["strict_sim"] == row["rvol_observations"] == 0


def test_float_receipts_cannot_be_backdated_or_double_counted():
    from tools.ross.review_sessions import float_context
    key = dict(symbol="HTCR", con_id=870512081)
    first = dict(key, requested_utc=at(1).isoformat(), received_utc=at(2).isoformat(),
                 display="698,353", shares=698353, provider="STOCKANALYSIS",
                 page_sha256="a"*64, url="https://stockanalysis.com/stocks/htcr/statistics/")
    second = dict(key, requested_utc=at(2).isoformat(), received_utc=at(3).isoformat(),
                  display="0.63M", shares=630000, provider="FINVIZ",
                  page_sha256="b"*64, url="https://finviz.com/stock?t=HTCR")
    receipts = [second, first, dict(first, cached=True), dict(second, con_id=42)]
    assert float_context(receipts, key, at(1))["state"] == "NO_VALID_RECEIPT"
    assert float_context(receipts, key, at(2))["state"] == "SINGLE_PROVIDER"
    assert float_context(receipts, key, at(3))["state"] == "CONFLICT"
    receipts.append(dict(second, page_sha256="c"*64))
    assert float_context(receipts, key, at(4))["state"] == "SINGLE_PROVIDER"


def test_phase_ratio_requires_known_adv_and_never_becomes_rvol():
    from src.strategies.ross_momentum.volume_review import evidence_at
    key = dict(symbol="RETO", con_id=956838252)
    row = dict(key, closed_minutes=5, phase_volume="300", adv20="200",
               phase_over_full_day_adv20="1.5", through_utc=at(1).isoformat(),
               phase_available_utc=at(2).isoformat(), available_utc=at(5).isoformat())
    assert "phase_over_full_day_adv20" not in evidence_at([row], key, at(3))
    value = evidence_at([row], key, at(5))
    assert value["phase_over_full_day_adv20"] == "1.5" and value["rvol"] is None
    row["phase_over_full_day_adv20"] = "9"
    assert evidence_at([row], key, at(5))["rvol_block"] == "INVALID_PHASE_RATIO"


def test_adjacent_adv_only_when_unambiguous_and_continuous():
    from tools.ross.review_sessions import adjacent_adv_context
    scope = dict(connection_epoch=12, phase="PRE", day="2026-12-23", build="7.5-pulse")
    key = dict(symbol="RETO", con_id=956838252)
    prior = dict(key, adv20="100", prior_dates=[str(20261101+i) for i in range(20)],
                 available_utc=at(10).isoformat())
    old = dict(scope, sample_seconds=[59], volume=dict(points=[prior]))
    event = dict(key, decision_utc=at(70).isoformat(),
                 volume=dict(phase_volume="120", available_utc=at(64).isoformat(), rvol=None))
    new = dict(scope, sample_seconds=[60], start=at(60).isoformat(),
               volume=dict(points=[dict(prior, adv20="200", available_utc=at(71).isoformat())]),
               natural=dict(events=[event]))
    for change in (dict(connection_epoch=13), dict(phase="AH"), dict(sample_seconds=[58]),
                   dict(volume=dict(points=[prior, dict(prior, adv20="200")]))):
        adjacent_adv_context(dict(old, **change), new)
        assert "prior_segment_adv_context" not in event
    adjacent_adv_context(old, new)
    value = event["prior_segment_adv_context"]
    assert value["phase_over_full_day_adv20"] == "1.2" and not value["execution_allowed"]
    assert value["evidence_utc"] == at(10).isoformat()
    assert value["available_utc"] == at(64).isoformat()
    assert event["volume"]["rvol"] is None


def test_handoff_activity_never_borrows_another_chart_or_late_window():
    from tools.ross.review_sessions import activity_at
    event = dict(symbol="HTCR", con_id=1, chart_request=3)
    first = dict(symbol="HTCR", con_id=1, request_id=3, end=100, available=at(101).isoformat())
    next_row = dict(first, end=105, available=at(106).isoformat())
    windows = [first, next_row, dict(first, request_id=4, end=105, available=at(105).isoformat())]
    assert activity_at(windows, event, at(105)) == first
    assert activity_at(windows, event, at(106)) == next_row
    assert activity_at(windows, event, at(115)) is None


def test_no_price_no_size_remains_rejected():
    from io import BytesIO, StringIO
    import csv
    from tools.ross.print_review import audit
    buf = StringIO()
    writer = csv.writer(buf)
    writer.writerow(["connection_epoch", "field", "received_utc", "value"])
    for size in ("0E-16", "10"):
        sample = f";{size};1798016401570;894809.0000000000000000;1.43777638;true"
        writer.writerow([1, "rt_rejected", at(1798016402).isoformat(),
                         json.dumps(dict(reason="PRICE", sample=sample, length=len(sample)))])
    raw = BytesIO()
    with ZipFile(raw, "w") as z:
        z.writestr("quote_events.csv", buf.getvalue())
    with ZipFile(raw) as z:
        report = audit(z, dict(execution_allowed=False, connection_epoch=1, quote_events=2,
                               quote_events_dropped=0, collector_build="7.5-pulse",
                               pulse=dict(counts={"rejected_PRICE": 2}, complete_tape=True,
                                          invalid_prints_since_connect=2)))
    assert report["counts"]["blank_price_zero_size"] == 1
    assert report["reasons"] == {"PRICE": 2} and report["decode_rate"] == 0


def test_opening_pair_proof_is_opt_in_and_never_refreshed():
    from src.strategies.ross_momentum.focus_activity import rotate_pairs

    boundary = datetime(2026, 12, 23, 14, 30, tzinfo=timezone.utc).timestamp()
    for offset, same, expected in ((0, True, True), (60, True, False), (0, False, False)):
        t = boundary + offset
        before = dict(run="r", phase="PRE", connection_epoch=3, ny_date="2026-12-23",
                      collector_build="7.6-pulse", execution_allowed=False, quote_events_dropped=0,
                      end_reason="ROTATE", capture_start_utc=at(t-900).isoformat(),
                      capture_end_utc=at(t+.02).isoformat(), source_sha256="a"*64)
        after = dict(before, phase="RTH", capture_start_utc=at(t+.01).isoformat(),
                     capture_end_utc=at(t+900).isoformat(), source_sha256=("a" if same else "b")*64)
        key = ("ABC", 1, 2, at(t-12).isoformat(), at(t-.15).isoformat())
        state, audit, index = {}, set(), {}
        rotate_pairs({key: dict(received=key[-1])}, before, state)
        assert not rotate_pairs({}, after, state.copy())
        assert rotate_pairs(index, after, state, audit_only=audit) == audit
        assert bool(audit) == expected
        if expected:
            assert index[key]["received"] == key[-1] and not state["tail"]


def test_disk_alert_preserves_reserve_and_deduplicates(capsys):
    from tools.ross.build_mdc7_focus import SPACE_CHECK
    ns = dict(ROOT="capture")
    exec(SPACE_CHECK, ns)
    level = None
    for mib in (5000, 4000, 3500, 1900, 1536, 1535, 1500, 5000, 3900):
        level, allowed = ns["check_space"](mib * 1024**2, level)
        assert allowed == (mib >= 1536)
    assert capsys.readouterr().out.count("MDC disk warning") == 4
