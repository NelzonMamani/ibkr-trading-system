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
