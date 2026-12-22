"""Stress illustrations, not historical fills."""
from unittest import TestCase

from src.strategies.ross_momentum.observation_scaling import scaling_study


def vtix(**options):
    fixture = dict(shares=4000, entry=350, stop=300, added=4000, add_price=400, cap=200000)
    return scaling_study(**dict(fixture, **options))


class ScalingStudyTest(TestCase):
    def test_request_does_not_raise_or_expand_stop(self):
        row = vtix()
        self.assertEqual(row["initial_risk_cents"], 200000)
        self.assertEqual(row["old_level_risk_cents"], 600000)
        self.assertEqual(row["pending_stress_cents"], 1800000)
        self.assertEqual(row["requested_stop_cents"], 375)
        self.assertEqual(row["active_stop_cents"], 300)
        self.assertEqual(row["uncovered"], 4000)
        self.assertIsNone(row["gross_at_stop_cents"])
        self.assertFalse(row["execution_allowed"])

    def test_ack_does_not_erase_interim_exposure(self):
        row = vtix(replacement="ACK")
        self.assertEqual(row["gross_at_stop_cents"], 0)
        self.assertTrue(row["peak_over_cap"])
        self.assertFalse(vtix(replacement="ACK", cap=1800000)["peak_over_cap"])

    def test_cancel_gap(self):
        row = vtix(replacement="CANCELLED")
        self.assertIsNone(row["active_stop_cents"])
        self.assertEqual(row["uncovered"], 8000)
        self.assertEqual(row["peak_stress_cents"], 3000000)

    def test_trim_requires_reconciled_remainder(self):
        opts = dict(replacement="ACK", trim=(1000, 450))
        row = vtix(**opts)
        self.assertEqual(row["excess_stop_shares"], 1000)
        self.assertIsNone(row["gross_at_stop_cents"])
        resized = vtix(**opts, resize_confirmed=True)
        self.assertEqual(resized["gross_at_stop_cents"], 75000)
        self.assertEqual(resized["remaining_shares"], 7000)

    def test_strict_inputs_and_fractional_mean(self):
        row = vtix(shares=2, added=1, replacement="ACK", trim=(1, 410), resize_confirmed=True)
        self.assertEqual(row["requested_stop_cents"], 367)
        self.assertEqual(row["partial_gross_numerator"], 130)
        self.assertEqual(row["partial_gross_denominator"], 3)
        for options in (dict(added=True), dict(add_price=349), dict(trim=(100, 450)),
                        dict(trim=(8000, 450), replacement="ACK"), dict(resize_confirmed=True)):
            with self.assertRaises(ValueError):
                vtix(**options)

    def test_costs_erode_breakeven_and_change_cap_result(self):
        row = vtix(replacement="ACK", stop_slippage_cents=2, fees_cents=500, cap=1800000)
        self.assertEqual(row["gross_at_stop_cents"], 0)
        self.assertEqual(row["stressed_stop_fill_cents"], 373)
        self.assertEqual(row["net_at_stressed_stop_cents"], -16500)
        self.assertEqual(row["stressed_peak_loss_cents"], 1808500)
        self.assertFalse(row["peak_over_cap"])
        self.assertTrue(row["stressed_over_cap"])
        self.assertFalse(row["execution_allowed"])

    def test_costs_after_trim_only_apply_stop_slippage_to_remainder(self):
        opts = dict(replacement="ACK", trim=(1000, 450), stop_slippage_cents=2,
                    fees_cents=500, cap=3000000)
        pending = vtix(**opts)
        self.assertIsNone(pending["net_at_stressed_stop_cents"])
        self.assertIsNone(pending["stressed_peak_loss_cents"])
        self.assertIsNone(pending["stressed_over_cap"])
        self.assertTrue(vtix(**dict(opts, cap=200000))["stressed_over_cap"])
        resized = vtix(**opts, resize_confirmed=True)
        self.assertEqual(resized["net_at_stressed_stop_cents"], 60500)
        self.assertFalse(resized["stressed_over_cap"])

    def test_uncovered_and_cancelled_stress(self):
        for state in ("CANCELLED", "PENDING"):
            row = vtix(replacement=state, stop_slippage_cents=500, fees_cents=200)
            self.assertIsNone(row["net_at_stressed_stop_cents"])
            self.assertEqual(row["stressed_peak_loss_cents"], 3000200)
            self.assertEqual(row["stressed_stop_fill_cents"], 0 if state == "PENDING" else None)

    def test_cost_input_validation(self):
        for name in ("stop_slippage_cents", "fees_cents"):
            for value in (True, -1, 1.1, None):
                with self.assertRaises(ValueError):
                    vtix(**{name: value})
