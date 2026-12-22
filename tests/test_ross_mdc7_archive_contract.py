"""Shared V7 offline replay, with no market connection or order authority."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from runpy import run_path
from unittest import TestCase

replay = run_path(str(Path(__file__).resolve().parents[1] / "tools/ross/replay_mdc_evidence.py"))
START = datetime(2026, 12, 22, 15, tzinfo=timezone.utc)


def at(n):
    return START + timedelta(seconds=n)


class MarketDataArchiveTest(TestCase):
    def test_only_ordinary_read_only_windows_supply_decisions(self):
        check = replay["check_capture"]
        meta = dict(collector_version="7.0", execution_allowed=False, quote_events_dropped=0,
                    phase="PRE", research_mode="ROSS_READ_ONLY")
        for phase in ("PRE", "RTH", "AH"):
            check(dict(meta, phase=phase))
        check(dict(collector_version="6.0", execution_allowed=False, quote_events_dropped=0))
        for changes in (dict(collector_version="8.0"), dict(phase="ON_PROBE"), dict(phase="CLOSED"),
                        dict(research_mode="RAW_ONLY"), dict(execution_allowed=True),
                        dict(quote_events_dropped=1), dict(quote_events_dropped=False)):
            with self.assertRaises(ValueError):
                check(dict(meta, **changes))

    def test_research_uses_bound_book_and_never_grants_selection(self):
        epoch = int(at(-30).timestamp()) * 10**9
        review = dict(symbol="XYZ", con_id=42, risk_off=[], finished_utc=at(.1).isoformat())
        event = dict(event_id="t", family="BULL_FLAG", bar_close_utc=at(0).isoformat(),
                     trigger_cents=100, stop_cents=95)
        book = dict(frozen_utc=at(1).isoformat(), quote_id=7, bid_cents=101, ask_cents=102)

        def row(n, bid):
            stamp = at(n).isoformat()
            return dict(symbol="XYZ", con_id=42, stream_id=7, connection_epoch=epoch,
                        requested_utc=at(-5).isoformat(), time_utc=stamp,
                        market_data_type=1, market_data_type_received_utc=at(-4).isoformat(),
                        last_trade_epoch=int(at(n).timestamp()), last_trade_epoch_received_utc=stamp,
                        bid_received_utc=stamp, ask_received_utc=stamp, bid=bid, ask=bid+.01)

        def run(first):
            return replay["research_path"](book, review, event,
                    {at(1): [first], at(2): [row(2, .94)]}, epoch)

        result = run(row(1, 1.01))
        self.assertFalse(result["execution_allowed"])
        self.assertFalse(result["selection_verified"])
        self.assertEqual(result["state"], "MATCHED")
        self.assertEqual(len(result["comparison"]["outcomes"]), 3)
        later_error = replay["research_path"](book, review, event, {
            at(1): [row(1, 1.01)], at(2): [row(2, .94)],
            at(3): [dict(row(3, .90), broker_error=1100)],
        }, epoch)
        self.assertEqual(later_error["path_end_reason"], "INTERRUPTED_BOOK")
        self.assertEqual(later_error["comparison"], result["comparison"])
        for sample in (dict(row(1, 1.01), stream_id=6), row(1, 1.02),
                       dict(row(1, 1.01), bid_received_utc=at(0).isoformat())):
            self.assertEqual(run(sample)["state"], "NO_BOUND_ENTRY")
