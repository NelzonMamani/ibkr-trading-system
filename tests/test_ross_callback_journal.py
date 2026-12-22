"""P01 callback and exit integrity. No SDK, network or broker connection."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from runpy import run_path
import unittest

from src.strategies.ross_momentum.observation_callbacks import QuoteJournal

study = run_path(str(Path(__file__).resolve().parents[1] / "tools/ross/replay_mdc_evidence.py"))
BASE = datetime(2026, 12, 22, 15, tzinfo=timezone.utc)


def at(seconds):
    return BASE + timedelta(seconds=seconds)


class JournalTest(unittest.TestCase):
    def setUp(self):
        self.item = dict(symbol="ABC", con_id=7, stream_id=11, requested_utc=at(-1).isoformat(),
                         market_data_type=1)

    def test_freeze_identity_and_preserve_sequence(self):
        journal = QuoteJournal(42, limit=1)
        journal.record(self.item, "bid", 1.02, at(1))
        journal.record(self.item, "ask", 1.03, at(2))
        self.item["symbol"] = "DEF"
        row, = journal.drain()
        self.assertEqual(row[:6], (1, at(1).isoformat(), 42, 11, "ABC", 7))
        journal.record(dict(self.item, stream_id=12), "bid", .98, at(3))
        self.assertEqual(journal.drain()[0][0], 3)
        self.assertEqual(journal.summary(), {"quote_events": 2, "quote_events_dropped": 1})

    def test_unbound_is_counted_not_published(self):
        j = QuoteJournal(42)
        j.record({}, "ask", 1.1, at(1))
        self.assertEqual(j.drain(), [])
        self.assertEqual(j.dropped, 1)

    def test_protective_bid_checked_on_same_stream(self):
        trade = dict(entry_utc=at(0).isoformat(), exit_utc=at(2).isoformat(), bid_cents=99)
        row = dict(self.item, bid_received_utc=at(1).isoformat(), market_data_type="1", feed_conflict="", bid=".99")
        check = study["exit_evidence"]
        ticks = [(at(1.000302), Decimal(99))]
        self.assertEqual(check(trade, 11, row, ticks), "MATCHED_BID")
        self.assertEqual(check(trade, 11, row, []), "NO_MATCHING_CALLBACK")
        self.assertEqual(check(trade, 12, row, ticks), "SUBSCRIPTION_CHANGED")
        self.assertEqual(check(trade, 11, row, ticks+[(at(1.000401), 98)]), "AMBIGUOUS_BID")
        self.assertEqual(check(trade, 11, dict(row, broker_error=1100), ticks), "INVALID_SNAPSHOT")

    def test_censored_path_does_not_claim_win(self):
        book = dict(frozen_utc=at(0).isoformat(), ask_cents=105, bid_cents=104)
        trigger = dict(stop_cents=95, trigger_cents=102)
        check = study["quote_path"]
        r = check(book, trigger, [(at(-1), 129), (at(4), 122), (at(121), 125)])
        self.assertEqual(r["status"], "NO_BOUNDARY_OBSERVED")
        self.assertEqual(r["spread_r"], .1)
        self.assertFalse(r["execution_allowed"])
        self.assertEqual(check(book, trigger, [(at(2), 94), (at(4), 125)])["status"], "STOP_OBSERVED")
        self.assertEqual(check(book, trigger, [(at(4), 125)])["status"], "TWO_R_OBSERVED")
        with self.assertRaises(ValueError):
            check(dict(book, bid_cents=95), trigger, [])

    def test_no_minute_lookahead(self):
        t = int(BASE.timestamp())
        identity = dict(symbol="ABC", con_id=1, request_id=8, connection_epoch=42)
        journal = [dict(identity, kind="TRADES_5S", start=t),
                   dict(identity, kind="REVIEW_BLOCKED", detail="missing current 1m",
                        bar_close_utc=at(10).isoformat(), finished_utc=at(11).isoformat())]
        row = dict(identity, kind="minute", state="COMPLETE", bar_size="1 min", what="TRADES",
                   use_rth=0, format_date=2, requested_utc=at(2).isoformat(), ended_utc=at(12).isoformat(),
                   items=[dict(date=str(t-60), volume="1", received_utc=at(3).isoformat())])
        check = study["continuity"]
        self.assertEqual(check(journal, [row])["no_minute_by_review"], 1)
        row["ended_utc"] = at(4).isoformat()
        self.assertEqual(check(journal, [row])["minute_received_before_close"], 1)
        self.assertEqual(check(journal, [dict(row, con_id=2)])["no_minute_by_review"], 1)
