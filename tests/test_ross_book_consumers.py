from datetime import datetime, timezone, timedelta
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch
from src.domain.quote_freshness import ross_intent_quote_rejection


class Consumers(TestCase):
    def test_gate(self):
        now = datetime.now(timezone.utc)
        t = now.isoformat()
        selection = dict(timestamp_source="LAST_TRADE", timestamp_utc=t)
        receipts = {"field.bid": t, "field.ask": t}
        snapshot = dict(selection, snapshot_asof_utc=t, snapshot_receipts=receipts)
        intent = NS(
            strategy_name="ross_momentum", quote_evidence=dict(selection=selection, snapshot=snapshot)
        )
        for mode in ["READ_ONLY", "PAPER", "LIVE"]:
            for key in receipts:
                self.assertIsNone(ross_intent_quote_rejection(intent, mode))
                receipts[key] = (now - timedelta(seconds=5)).isoformat()
                self.assertEqual(ross_intent_quote_rejection(intent, mode), "MD_STALE")
                receipts[key] = t

    def test_refresh(self):
        from src.scanner import scanner_runner as runner

        now = datetime.now(timezone.utc)
        t = now.isoformat()
        ctx = dict(
            symbol="ABC",
            con_id=42,
            quote_request_id=1,
            quote_timestamp_source="LAST_TRADE",
            quote_timestamp_utc=t,
            snapshot_evidence=dict(
                field_received_at_utc=dict(bid=t, ask=(now - timedelta(seconds=5)).isoformat())
            ),
        )
        rebuilt = dict(
            ctx, quote_request_id=2, snapshot_evidence=dict(field_received_at_utc=dict(bid=t, ask=t))
        )
        provider = Mock()
        provider.refresh_quote.return_value = NS(
            symbol="ABC", timestamp_utc=t, timestamp_source="LAST_TRADE", request_id=2
        )
        with (
            patch.object(runner, "_stale_market_data_drop", return_value=None),
            patch.object(runner, "_build_symbol_context", return_value=rebuilt),
        ):
            for _ in range(2):
                runner._refresh_shortlisted_quote(ctx, provider, "RTH", {}, ross_book=True)
        self.assertEqual(ctx["ross_side_refresh"], "FRESH_SIDES")
        provider.refresh_quote.assert_called_once_with("ABC")
