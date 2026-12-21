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

    def test_abcd_requires_a_new_cross_even_after_restart(self):
        opened = datetime(2026, 12, 21, 14, 40, tzinfo=timezone.utc)
        result = PatternResult("P_ABCD", "ABCD", PatternFamily.BREAKOUT, True,
                               Direction.LONG, 0.95, [], trigger_level=3.20, stop_level=3.00)
        step = timedelta(seconds=10)
        bars = [Candle(3.18, 3.40, 3.10, close, 100 + i, opened + i*step)
                for i, close in enumerate((3.19, 3.25, 3.32, 3.20, 3.28))]
        for i, expected in enumerate((True, False, False, True), 1):
            pair = tuple(bars[i-1:i+1])
            inputs = SimpleNamespace(execution_refinement_timeframe="10s",
                                     timeframe_candles={"10s": pair},
                                     timeframe_provenance={"10s": "PRESENT"},
                                     observed_at_utc=opened+(i+1)*step,
                                     liquidity_context=SimpleNamespace(rvol=5))
            self.assertEqual(execution_confirmation(inputs, "ABCD", result, 7, "IGNORE"),
                             (pair, 3.00) if expected else None)

    def test_clock_loop_preserves_detector_occurrence(self):
        from unittest.mock import patch
        from src.strategies.ross_momentum.sim_family_triggers import TRIGGERS

        opened = datetime(2026, 12, 21, 14, 40, tzinfo=timezone.utc)
        result = PatternResult("P_HOD_BREAK", "HOD break", PatternFamily.BREAKOUT, True,
                               Direction.LONG, 0.95, [], trigger_level=3.20, stop_level=3.00)
        pair = (Candle(3.10, 3.19, 3.08, 3.18, 100, opened-timedelta(seconds=10)),
                Candle(3.18, 3.31, 3.15, 3.30, 200, opened))
        inputs = SimpleNamespace(execution_refinement_timeframe="10s",
                                 timeframe_candles={"10s": pair},
                                 timeframe_provenance={"10s": "PRESENT"},
                                 observed_at_utc=opened+timedelta(seconds=10),
                                 liquidity_context=SimpleNamespace(rvol=5))
        indices = []

        def record(payload, context):
            indices.append(payload["canonical_result_index"])
            return {}

        with patch.dict(TRIGGERS, HOD_BREAK=record):
            for index in (0, 7, -1, True, None):
                execution_confirmation(inputs, "HOD_BREAK", result, index, "IGNORE")
        self.assertEqual(indices, [0, 7])

    def test_idle_candle_cannot_reset_or_confirm_abcd(self):
        opened = datetime(2026, 12, 21, 14, 40, tzinfo=timezone.utc)
        result = PatternResult("P_ABCD", "ABCD", PatternFamily.BREAKOUT, True,
                               Direction.LONG, 0.95, [], trigger_level=3.20, stop_level=3.00)
        for tf, seconds in (("10s", 10), ("1m", 60), ("5m", 300)):
            step = timedelta(seconds=seconds)
            for prior, current in ((0, 100), (100, 0), (100, 100)):
                with self.subTest(tf=tf, prior=prior, current=current):
                    pair = (Candle(3.20, 3.20, 3.20, 3.20, prior, opened-step),
                            Candle(3.25, 3.25, 3.25, 3.25, current, opened))
                    inputs = SimpleNamespace(execution_refinement_timeframe=tf,
                                             timeframe_candles={tf: pair},
                                             timeframe_provenance={tf: "PRESENT"},
                                             observed_at_utc=opened+step,
                                             liquidity_context=SimpleNamespace(rvol=5))
                    self.assertEqual(execution_confirmation(inputs, "ABCD", result, 7, "IGNORE"),
                                     (pair, 3.00) if prior and current else None)
