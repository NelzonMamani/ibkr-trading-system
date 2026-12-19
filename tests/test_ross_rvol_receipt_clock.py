"""Protect synthetic ADV20 controls across UTC / New York midnight."""
from datetime import datetime, timezone

import unittest

from ross_rvol_test_support import strict_rvol_receipts


CASES = [
    ("2026-12-18T00:15:00+00:00", "2026-12-16"),
    ("2026-12-18T04:59:59+00:00", "2026-12-16"),
    ("2026-12-18T05:00:00+00:00", "2026-12-17"),
    ("2026-07-14T03:59:59+00:00", "2026-07-10"),
    ("2026-07-14T04:00:00+00:00", "2026-07-13"),
    ("2026-12-17T19:15:00-05:00", "2026-12-16"),
]


class TestSyntheticReceipts(unittest.TestCase):
    def test_synthetic_adv20_uses_new_york_day(self):
        for when, latest in CASES:
            with self.subTest(when=when):
                self.check_receipts(when, latest)

    def check_receipts(self, when, latest):
        stamp = datetime.fromisoformat(when)
        quote, basis = strict_rvol_receipts(
            symbol="DEMO", con_id=13, shares=2_000_000, average=400_000,
            request_id=5, observed_at=stamp,
        )
        dates = basis["selected_dates"]
        assert len(set(dates)) == len(dates) == 20
        assert dates[-1] == latest
        assert quote["received_at_utc"] == basis["completed_at_utc"] == stamp.astimezone(timezone.utc).isoformat()
