"""Offline regression for invalid levels at the shared Ross PMH trigger."""

import unittest

from src.strategies.common.triggers.trigger_premarket_high_break import evaluate_premarket_high_break_trigger


class PMHTriggerLevelTests(unittest.TestCase):
    def evaluate(self, **payload):
        candles = [
            dict(open=0.98, high=1.00, low=0.95, close=0.99, volume=900),
            dict(open=0.99, high=1.05, low=0.98, close=1.03, volume=1400),
        ]
        return evaluate_premarket_high_break_trigger(payload, {"candles": candles})

    def test_bad_levels_never_arm_or_fire(self):
        for field in ("trigger_level", "invalidation_level"):
            for value in (True, False, 0, -1, "nan", float("inf"), float("-inf"), 10**400):
                with self.subTest(field=field, value=value):
                    result = self.evaluate(**{"trigger_level": 1.0, field: value})
                    self.assertEqual(result["trigger_state"], "BLOCKED")
                    self.assertFalse(result["trigger_ready_now"])

    def test_valid_break_preserves_optional_invalidation(self):
        for value, expected in ((None, 1.0), ("0.96", 0.96)):
            result = self.evaluate(trigger_level="1.00", invalidation_level=value)
            self.assertEqual(result["trigger_state"], "FIRED")
            self.assertEqual(result["invalidation_price_reference"], expected)
