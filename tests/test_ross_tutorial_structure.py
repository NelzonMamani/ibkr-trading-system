from datetime import datetime, timedelta, timezone
from unittest import TestCase

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.observation_replay import trigger_event
from src.strategies.ross_momentum.observation_structure import structure_study


class TutorialStructureTest(TestCase):
    def setUp(self):
        self.at = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)
        self.stock = CandidateIdentity("XYZ", con_id=42, currency="USD")
        self.events = [trigger_event(self.stock, family, family, tf, self.at-timedelta(seconds=w), 500, 475)
                       for family, tf, w in (("BULL_FLAG", "5m", 300), ("ABCD", "1m", 60),
                                             ("MICRO_PULLBACK", "10s", 10))]

    def study(self, prices, events=None):
        bars = [Candle(p, p, p, p, 100, self.at-timedelta(seconds=10*(len(prices)-i)))
                for i, p in enumerate(prices)]
        return structure_study(self.stock, {"10s":bars}, events or self.events, self.at)

    def test_one_opportunity_preserves_three_labels(self):
        result = self.study([5]*30 + [5.1])
        self.assertFalse(result["execution_allowed"])
        self.assertEqual(result["resolved_count"], 1)
        self.assertEqual(len(next(iter(result["groups"].values()))), 3)
        self.assertEqual(result["unresolved"], [])

    def test_two_crosses_do_not_merge_slow_signals(self):
        result = self.study([5]*28 + [5.1,5,5.1])
        self.assertEqual(len(result["unresolved"]), 2)
        self.assertEqual(result["resolved_count"], 1)
        self.assertEqual(self.study([5,5])["resolved_count"], 0)

    def test_unequal_levels_and_foreign_id(self):
        events = [self.events[0], dict(self.events[1],trigger_cents=505), dict(self.events[2],event_id="99:X")]
        result = self.study([5]*30 + [5.1], events)
        self.assertEqual(result["resolved_count"], 2)
        self.assertEqual(result["unresolved"], ["99:X"])

    def test_shape_ignores_trigger_candle(self):
        cup = [4,4,4,4,4,5,4,3,3.5,4,5,4.7,4.8]
        def shape(prices):
            return self.study(prices)["shape_by_timeframe"]["10s"]
        self.assertEqual(shape(cup+[6]),shape(cup+[1]))
        self.assertEqual(shape(cup+[6])["status"], "SHORT_SHALLOW_HANDLE")
        base = [4]*6+[5,3,4,4.9,4,4.1,4.2]
        self.assertEqual(shape(base+[6])["status"], "FAILED_CHALLENGE_BASE_HELD")
        self.assertEqual(shape(base[:-1]+[2,6])["status"], "FIRST_LOW_LOST")
        self.assertEqual(shape(cup[:-3]+[5.1,4.7,4.8,6])["status"], "RIM_ALREADY_BROKEN")
