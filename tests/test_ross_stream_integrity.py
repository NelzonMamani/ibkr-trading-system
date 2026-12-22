"""Read-only regression cases for overlapping five-second callback deliveries."""
from datetime import datetime, timezone
from unittest import TestCase

from src.strategies.ross_momentum.observation_stream import ClosedTradeStream


BASE = int(datetime(2026, 12, 21, 14, 40, tzinfo=timezone.utc).timestamp())


def stamp(offset):
    return datetime.fromtimestamp(BASE + offset, timezone.utc).isoformat()


class StreamIntegrityTest(TestCase):
    def setUp(self):
        self.stream = ClosedTradeStream("XYZ", 42, 9, 71)

    def bar(self, offset, received=None, *, shares=100, close=3.01, stream=None):
        return (stream or self.stream).push(
            9, 71, BASE + offset, 3, 3.02, 2.90, close, shares,
            stamp(offset + 5 if received is None else received),
        )

    def test_repeated_half_does_not_reset_or_add_volume(self):
        for offset in range(0, 60, 5):
            self.bar(offset)
        before = self.stream.frames_at(stamp(60))
        for offset in (0, 30, 50, 55):
            self.assertIsNone(self.bar(offset, 61))
        self.assertEqual(self.stream.frames_at(stamp(61)), before)
        self.assertFalse(self.stream.conflicted)
        self.bar(60)
        self.assertIsNone(self.bar(55, 66))
        new = self.bar(65)
        self.assertEqual(new["bars"]["10s"], 7)
        self.assertEqual(new["volume"], 200)
        self.assertEqual(self.stream.frames_at(stamp(71))["1m"][-1].volume, 1200)
        self.assertFalse(new["execution_allowed"])

    def test_changed_prices_or_volume_still_retire_subscription(self):
        for changes in (dict(close=3.02), dict(shares=101)):
            stream = ClosedTradeStream("XYZ", 42, 9, 71)
            for offset in (0, 5, 10):
                self.bar(offset, stream=stream)
            with self.assertRaises(ValueError):
                self.bar(0, 16, stream=stream, **changes)
            self.assertTrue(stream.conflicted)

    def test_late_fill_does_not_repair_missing_half(self):
        self.bar(0)
        self.bar(10)
        with self.assertRaises(ValueError):
            self.bar(5, 16)
        self.assertTrue(self.stream.conflicted)

    def test_snapshot_has_its_own_bounded_repeat_history(self):
        for offset in range(0, 60, 5):
            self.bar(offset)
        snapshot = self.stream.snapshot()
        self.bar(60)
        self.assertIsNone(self.bar(0, 66, stream=snapshot))
        with self.assertRaises(ValueError):
            self.bar(0, 66)
        self.assertTrue(self.stream.conflicted)
        self.assertFalse(snapshot.conflicted)

    def test_idle_repeats_do_not_block_a_genuine_later_trade(self):
        self.bar(0, shares=0)
        self.bar(5, shares=0)
        self.assertIsNone(self.bar(0, 11, shares=0))
        self.bar(10)
        result = self.bar(15)
        self.assertEqual(result["bars"]["10s"], 1)
        self.assertEqual(result["volume"], 200)
