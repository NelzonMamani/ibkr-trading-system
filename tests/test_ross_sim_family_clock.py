"""A detached SIM confirmation must still use the latest closed execution pair."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase

from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.patterns.pattern_types import Direction, PatternFamily, PatternResult
from src.strategies.ross_momentum.sim_family_triggers import execution_confirmation


class ExecutionClockTest(TestCase):
    def test_hod_cross_only_on_current_completed_bar(self):
        opened = datetime(2026, 12, 21, 14, 40, tzinfo=timezone.utc)
        result = PatternResult("P_HOD_BREAK", "HOD break", PatternFamily.BREAKOUT, True,
                               Direction.LONG, 0.95, [], trigger_level=3.20, stop_level=3.00)
        for tf, seconds in (("10s", 10), ("1m", 60), ("5m", 300)):
            with self.subTest(tf=tf):
                step = timedelta(seconds=seconds)
                pair = (Candle(3.10, 3.19, 3.08, 3.18, 100, opened-step),
                        Candle(3.18, 3.31, 3.15, 3.30, 200, opened))
                inputs = SimpleNamespace(execution_refinement_timeframe=tf,
                                         timeframe_candles={tf: pair},
                                         timeframe_provenance={tf: "PRESENT"},
                                         liquidity_context=SimpleNamespace(rvol=5))

                def check(at):
                    inputs.observed_at_utc = at
                    return execution_confirmation(inputs, "HOD_BREAK", result, 0, "IGNORE")

                self.assertEqual(check(opened + step), (pair, 3.00))
                self.assertIsNone(check(opened + step - timedelta(microseconds=1)))
                self.assertIsNone(check(opened + 2*step))
                self.assertIsNone(check(opened.replace(tzinfo=None)))
