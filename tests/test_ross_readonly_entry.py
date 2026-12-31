"""No broker, account, live streams or persisted client data."""

import csv
import io
import json
import unittest
from datetime import UTC, datetime, timedelta
from zipfile import ZipFile
from research.ross_entry.observer import native_selection, review
from research.ross_selection.incremental import _check_csv


def instant(t):
    return (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=t)).isoformat()


def sample(
    *,
    blocked=False,
    wrong=False,
    delayed=False,
    phase="RTH",
    repeat=False,
    dropped=0,
    total=4,
    final_seq=4,
):
    meta = dict(
        quote_events_dropped=dropped,
        quote_events=total,
        connection_epoch=12,
        phase=phase,
        client_id=71,
        execution_allowed=False,
        capture_start_utc=instant(1),
        capture_end_utc=instant(45),
    )
    selection = "symbol,con_id,frozen_utc,pillar_match,risk_hold,execution_allowed,scanner_fresh,quote_valid\n"
    selection += f"SYN,10,{instant(41)},True,{blocked},False,True,True\n"
    if repeat:
        selection += f"SYN,11,{instant(41.05)},False,False,False,True,True\n"
    bars = []
    for t, p, v in zip(
        range(15, 41, 5),
        (320, 330, 345, 360, 335, 350),
        (20000, 20000, 20000, 30000, 20000, 10000),
    ):
        bars.append(
            json.dumps(
                dict(
                    kind="TRADES_5S",
                    symbol="SYN",
                    con_id=10,
                    execution_allowed=False,
                    connection_epoch=12,
                    request_id=20,
                    start=t - 5,
                    received_utc=instant(t + 0.001),
                    volume=v,
                    ohlc=[
                        p / 100,
                        (p + 2) / 100,
                        (334 if t == 40 else p - 2) / 100,
                        p / 100,
                    ],
                )
            )
        )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        "sequence received_utc connection_epoch stream_id symbol con_id requested_utc field value market_data_type feed_conflict broker_error".split()
    )
    for i, (t, b, a, bs, size) in enumerate(
        [
            (40.1, 305, 306, 400, 100),
            (40.6, 340, 346, 200, 500),
            (41, 340, 341, 400, 100),
            (42, 340, 341, 400, 100),
        ]
    ):
        payload = dict(
            epoch=12,
            stream=1,
            symbol="SYN",
            con_id=11 if wrong else 10,
            second=int(t),
            sent=instant(1),
            received=instant(t),
            bid=b / 100,
            ask=a / 100,
            bid_size=bs,
            ask_size=size,
            id=3,
        )
        writer.writerow(
            [
                i + 1 if i < 3 else final_seq,
                instant(t),
                12,
                1,
                "SYN",
                10,
                instant(1),
                "paired_book",
                json.dumps(payload),
                3 if delayed else 1,
                "",
                "",
            ]
        )
    z = io.BytesIO()
    with ZipFile(z, "w") as w:
        w.writestr("focus_bars.jsonl", "\n".join(bars))
        w.writestr("quote_events.csv", buf.getvalue())
    with ZipFile(z) as archive:
        data, health = review(archive, meta, selection)
        _check_csv(data)
        return list(csv.DictReader(io.StringIO(data))), health


class ObservationTests(unittest.TestCase):
    def test_support(self):
        rows, health = sample()
        self.assertEqual(1, health["supported_pairs"])
        self.assertIs(health["execution_allowed"], False)
        item = next(x for x in rows if x["paired"] == "True")
        self.assertEqual(
            (item["at"], item["receipt"], item["rule"], item["execution_allowed"]),
            ("41100000", "42000000", "covered_offer", "False"),
        )

    def test_rejections(self):
        for k in ("blocked", "wrong", "delayed", "repeat"):
            with self.subTest(k=k):
                self.assertEqual(0, sample(**{k: True})[1]["paired"])
        with self.assertRaises(ValueError):
            sample(phase="CLOSED")

    def test_incomplete_callbacks(self):
        for changes in (
            dict(dropped=1),
            dict(total=5),
            dict(final_seq=5),
            dict(final_seq=3),
            dict(total=None),
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                sample(**changes)

    def test_native(self):
        row = dict(
            utc=instant(41),
            asof=instant(40),
            con_id=10,
            phase="RTH",
            pct_change_qualification_usable=True,
            pct_change_resolved=11,
            last_price=3,
            rvol_source="MDC_SHARES",
            rvol_calculated_utc=instant(41),
            rvol=6,
            rvol_cumulative=2000000,
            float_shares=18000000,
            catalyst_present=None,
        )
        self.assertEqual("MATCH", native_selection(row))
        self.assertEqual("REJECT", native_selection(dict(row, halted=True)))
        self.assertEqual(
            "REJECT", native_selection(dict(row, rvol_source="UNIT_CONFLICT"))
        )
        self.assertEqual("UNKNOWN", native_selection(dict(row, asof=instant(42))))
        self.assertEqual("UNKNOWN", native_selection(dict(row, asof=instant(38))))

    def test_optional_reports(self):
        from research.ross_selection.checks import Incremental

        fixture = Incremental()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.source()
        names = {
            k.split("/")[-1]: v for k, v in fixture.poll(entry_review=review).items()
        }
        self.assertIn("entry_evidence.csv", names)
        self.assertFalse(json.loads(names["entry_health.json"])["execution_allowed"])
        fixture.source(1)

        def broken(*args):
            raise ValueError("private-test-string")

        names = {
            k.split("/")[-1]: v for k, v in fixture.poll(entry_review=broken).items()
        }
        self.assertTrue(
            {"selection79.csv", "expansion79.csv", "coverage.json"} <= names.keys()
        )
        self.assertNotIn("entry_evidence.csv", names)
        self.assertEqual(
            json.loads(names["entry_health.json"])["status"], "INCOMPATIBLE"
        )
        self.assertNotIn(b"private-test-string", b"".join(names.values()))
