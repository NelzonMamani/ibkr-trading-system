"""Verify measurement separation, causality, numeric precision and resets."""

from datetime import datetime, timezone, timedelta
import json
from io import BytesIO
from unittest import TestCase
from zipfile import ZipFile
from src.strategies.ross_momentum.volume_review import review


class VolumeReview(TestCase):
    def sample(self, phase="RTH", change=lambda m, d, r: None):
        t = datetime(
            2026,
            12,
            22,
            {"RTH": 14, "AH": 21, "PRE": 9}[phase],
            30 if phase == "RTH" else 0,
            tzinfo=timezone.utc,
        )
        clock = lambda s: (t + timedelta(seconds=s)).isoformat()
        meta = dict(
            phase=phase,
            execution_allowed=False,
            ny_date="2026-12-22",
            connection_epoch=int(t.timestamp() - 10) * 10**9,
            capture_start_utc=clock(0),
            capture_end_utc=clock(900),
        )
        common = dict(symbol="ABC", con_id=42, what="TRADES", state="COMPLETE")
        daily = dict(
            common,
            kind="daily",
            duration="35 D",
            requested_utc=clock(65),
            ended_utc=clock(67),
            bar_size="1 day",
            format_date=1,
            use_rth=1,
            items=[],
        )
        for n in range(1, 36):
            day = t.date() - timedelta(days=n)
            if day.weekday() < 5:
                daily["items"].append(
                    dict(date=day.strftime("%Y%m%d"), volume="20", received_utc=clock(66))
                )
        minute = dict(
            common,
            kind="minute",
            requested_utc=clock(61),
            ended_utc=clock(62),
            bar_size="1 min",
            format_date=2,
            use_rth=0,
            items=[
                dict(date=str(int(t.timestamp()) + offset), received_utc=clock(61), volume="100")
                for offset in (0, 60)
            ],
        )
        change(meta, daily, minute)
        with ZipFile(BytesIO(), "w") as z:
            z.writestr("metadata.json", json.dumps(meta))
            z.writestr("history.json", json.dumps([daily, minute]))
            return review(z)

    def test_cutoff(self):
        (p,) = self.sample()["points"]
        self.assertEqual(p["phase_volume"], "100")
        self.assertEqual(p["rvol"], "5")
        self.assertTrue(p["at_least_5x"])
        self.assertEqual(p["available_utc"], "2026-12-22T14:31:07+00:00")

    def test_fractional(self):
        (p,) = self.sample(change=lambda m, d, r: d["items"][0].update(volume="20.000000000001"))[
            "points"
        ]
        self.assertFalse(p["at_least_5x"])

    def test_market_hours_separate(self):
        for phase in ["PRE", "AH"]:
            r = self.sample(phase)
            self.assertIsNone(r["points"][0]["rvol"])
            self.assertFalse(r["native_tick8_verified"])
            self.assertFalse(r["same_clock_verified"])

    def test_contract(self):
        for change in (
            lambda m, d, r: d.update(con_id=1),
            lambda m, d, r: d.update(connection_epoch=1),
            lambda m, d, r: d.update(items=d["items"][:19]),
        ):
            self.assertIsNone(self.sample(change=change)["points"][0]["rvol"])

    def test_reject_invalid_minutes(self):
        for change in (
            lambda m, d, r: r["items"].append(r["items"][0]),
            lambda m, d, r: r["items"].pop(0),
            lambda m, d, r: r["items"][0].update(volume="NaN"),
            lambda m, d, r: r.update(ended_utc=m["capture_start_utc"]),
        ):
            self.assertFalse(self.sample(change=change)["points"])
