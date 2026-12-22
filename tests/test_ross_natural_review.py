from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from src.strategies.ross_momentum.natural_review import review


def at(second):
    return f"2026-12-22T15:00:{second:02d}+00:00"


def archive(duplicate=False, fresh=False, wrong=False):
    meta = dict(
        connection_epoch=1, execution_allowed=False, capture_start_utc=at(0), capture_end_utc=at(50)
    )
    identity = dict(
        symbol="ABC", con_id=11, execution_allowed=False, connection_epoch=1, request_id=100
    )
    trigger = dict(event_id="abc", family="ABCD", bar_close_utc=at(10))
    row = dict(
        identity,
        kind="CHART_REVIEW",
        decision_utc=at(11),
        finished_utc=at(12),
        bar_close_utc=at(10),
        triggers=[trigger],
        risk_off=[],
    )
    event = dict(
        identity,
        kind="FRESH_BOOK_STUDY" if fresh else "NO_FRESH_BOOK",
        frozen_utc=at(13),
        event_id="abc",
    )
    if wrong:
        event["request_id"] = 101
    sim = dict(identity, lane="E3_DIRECT_SIM", state="FLAT", event_id="abc")
    e1 = dict(identity, lane="E1_SELECTION", state="SELECTED", decision_utc=at(14), manual_symbol=False)
    b = BytesIO()
    with ZipFile(b, "w") as z:
        z.writestr("metadata.json", json.dumps(meta))
        z.writestr("ross_tests.jsonl", "\n".join(map(json.dumps, [sim, e1])))
        z.writestr("focus_bars.jsonl", "\n".join(map(json.dumps, [row] * (1 + duplicate) + [event])))
    return ZipFile(b)


class TestNatural(TestCase):
    def test_reject_wrong_request_and_duplicate(self):
        for options in [dict(wrong=True), dict(duplicate=True)]:
            with archive(**options) as z, self.assertRaises(ValueError):
                review(z)

    def test_no_lookahead_or_direct_promotion(self):
        for fresh in (False, True):
            with archive(fresh=fresh) as z:
                result = review(z)
                self.assertEqual(result["strict_sim"], 0)
                self.assertEqual(result["prior_selection_states"], {"NO_UNIQUE_PRIOR_SELECTION": 1})

    def test_handoff_coverage(self):
        for gap in (0, 1):
            outcome = dict(
                event_id="abc",
                symbol="ABC",
                con_id=11,
                connection_epoch=1,
                decision_utc=at(13),
                state="FLAT",
                shares=1,
                entry_id=7,
                entry_utc=at(13),
                exit_utc=at(14),
                reconnect_count=0,
                resubscription_count=gap,
                missing_observation_seconds=0,
            )
            with (
                archive(fresh=True) as z,
                patch("src.strategies.ross_momentum.natural_review._replay", return_value=[outcome]),
            ):
                self.assertEqual(review(z, previous_day="20261221")["strict_sim"], 1 - gap)
