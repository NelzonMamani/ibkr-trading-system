from datetime import datetime, timedelta, timezone
from unittest import TestCase

from src.strategies.common.triggers.trigger_abcd_continuation import evaluate_abcd_continuation_trigger


class RossAbcdBarClock(TestCase):
    def test_indexed_abcd_waits_for_the_actual_execution_close(self):
        start = datetime(2026, 12, 21, 14, 35, tzinfo=timezone.utc)
        for tf, seconds in (("10s", 10), ("1m", 60), ("5m", 300)):
            delta = timedelta(seconds=seconds)
            bars = [dict(timestamp=start-delta, open=3, low=3, high=3.1, close=3.1, volume=100),
                    dict(timestamp=start, open=3.1, low=3.1, high=3.3, close=3.25, volume=200)]
            data = dict(source="canonical_pattern_result", canonical_result_index=0,
                        ross_occurrence_authority=True, trigger_level=3.2)
            def fires():
                return evaluate_abcd_continuation_trigger(data, {"candles": bars})["trigger_ready_now"]
            with self.subTest(timeframe=tf):
                self.assertFalse(fires())
                stream = data["execution_stream"] = dict(execution_trigger_timeframe=tf)
                stream["observed_at_utc"] = (start+delta-timedelta(microseconds=1)).isoformat()
                self.assertFalse(fires())
                stream["observed_at_utc"] = (start+delta).isoformat()
                self.assertTrue(fires())
                stream["observed_at_utc"] = (start+2*delta-timedelta(microseconds=1)).isoformat()
                self.assertTrue(fires())
                stream["observed_at_utc"] = (start+2*delta).isoformat()
                self.assertTrue(fires(), "a delayed snapshot may still be inside the policy window")
                maximum = {"10s": 60, "1m": 180, "5m": 900}[tf]
                stream["observed_at_utc"] = (start+timedelta(seconds=maximum)).isoformat()
                self.assertTrue(fires())
                stream["observed_at_utc"] = (start+timedelta(seconds=maximum, microseconds=1)).isoformat()
                self.assertFalse(fires())
                stream["observed_at_utc"] = (start+delta+timedelta(seconds=1)).isoformat()
                for bar in bars:
                    bar["timestamp"] += timedelta(seconds=1)
                self.assertFalse(fires(), "off-grid bars cannot establish a breakout")
                for bar in bars:
                    bar["timestamp"] -= timedelta(seconds=1)
                bars[0]["timestamp"] -= delta
                self.assertFalse(fires())
