"""Optional BidAsk receipts for supervised research. Never update strategy tickers."""
from datetime import datetime, timezone
from time import monotonic

from src.strategies.ross_momentum.focus_bidask import paired_quote


def subscribe(client, ticker, journal):
    if not all(callable(getattr(client, k, None)) for k in ("reqTickByTickData", "cancelTickByTickData")):
        return
    rid = None
    try:
        with client._lock:
            cid = ticker.contract.conId
            pairs = client.__dict__.setdefault("_ross_pairs", {})
            recent = client.__dict__.setdefault("_ross_pair_sent", {})
            # A new primary may replace a stalled subscription at 10s, before
            # the supplemental contract's 16s cooldown ends. Retry only deferred
            # starts, never a dispatched request (including uncertain errors).
            if (any(pair["parent"] is ticker for pair in pairs.values())
                    or getattr(ticker, "rossPairAttempted", False)
                    or getattr(client, "_ross_pair_cancel_uncertain", None) == ticker.volumeConnectionEpoch
                    or len(pairs) >= 5 or monotonic() - recent.get(cid, -100) < 16
                    or not client.paper_focus_current(ticker) or client._ross_paper_journal is not journal
                    or client._stop_event.is_set() or journal.failed or journal.closed):
                return
            ticker.rossPairAttempted = True
            rid = client._next_req_id()
            client._register_request(rid, "ROSS_PAPER_PAIR", ticker.contract)
            recent[cid] = monotonic()
            pairs[rid] = dict(parent=ticker, journal=journal, second=0, invalid=False,
                              sent=datetime.now(timezone.utc).isoformat())
        client.reqTickByTickData(rid, ticker.contract, "BidAsk", 0, False)
        journal.record("PAIR_REQUESTED", request=ticker.reqId, pair_request=rid,
                       epoch=ticker.volumeConnectionEpoch, con_id=cid, symbol=ticker.contract.symbol)
    except Exception as exc:
        invalidate(client, rid)
        journal.record("PAIR_UNAVAILABLE", request=ticker.reqId, error=type(exc).__name__)


def invalidate(client, rid):
    with client._lock:
        pair = getattr(client, "_ross_pairs", {}).get(rid)
        if pair:
            pair["invalid"] = True


def retire(client, ticker=None):
    with client._lock:
        pairs = getattr(client, "_ross_pairs", {})
        owned = []
        for rid, pair in tuple(pairs.items()):
            if ticker is not None and pair["parent"] is not ticker:
                continue
            del pairs[rid]
            if (client._request_type_by_req_id.get(rid) == "ROSS_PAPER_PAIR"
                    and not client._request_id_conflicted(rid)):
                client._request_type_by_req_id.pop(rid)
                client._request_context_by_req_id.pop(rid, None)
                if ticker is not None:
                    owned.append(rid)
    for rid in owned:
        try:
            client.cancelTickByTickData(rid)
        except Exception as exc:
            client._ross_pair_cancel_uncertain = ticker.volumeConnectionEpoch
            client._ross_paper_journal.record("PAIR_CANCEL_FAILED", pair_request=rid, error=type(exc).__name__)


def receive(client, rid, second, bid, ask, bs, size, flags):
    now = datetime.now(timezone.utc)
    with client._lock:
        pair = getattr(client, "_ross_pairs", {}).get(rid)
        if not pair or pair["invalid"]:
            return
        t, log = pair["parent"], pair["journal"]
        if (client._ross_paper_journal is not log or log.failed or log.closed
                or client._stop_event.is_set() or not client.paper_focus_current(t)
                or client._request_type_by_req_id.get(rid) != "ROSS_PAPER_PAIR"
                or client._request_id_conflicted(rid) or client._request_id_conflicted(t.reqId)
                or not t.marketDataTypeConfirmed or t.marketDataType != 1 or not t.marketDataTypeReceivedAt
                or type(second) is not int or second < pair["second"]
                or getattr(flags, "bidPastLow", True) or getattr(flags, "askPastHigh", True)):
            return
        sample = dict(id=rid, symbol=t.contract.symbol, con_id=t.contract.conId,
                      stream=t.reqId, epoch=t.volumeConnectionEpoch, second=second,
                      sent=pair["sent"], received=now.isoformat(), bid=str(bid), ask=str(ask),
                      bid_size=str(bs), ask_size=str(size))
        source = dict(symbol=t.contract.symbol, con_id=t.contract.conId, stream_id=t.reqId,
                      connection_epoch=t.volumeConnectionEpoch, market_data_type=1,
                      requested_utc=t.requestStartedAt.isoformat(),
                      market_data_type_received_utc=t.marketDataTypeReceivedAt.isoformat())
        if paired_quote(source, sample, now) is None:
            return
        pair["second"] = second
        log.record("QUOTE_FIELD", symbol=t.contract.symbol, con_id=t.contract.conId,
                   request=t.reqId, epoch=t.volumeConnectionEpoch, confirmed=True, feed=1,
                   feed_at=t.marketDataTypeReceivedAt, requested_at=t.requestStartedAt,
                   received_at=now, continuous=True, field="paired_book", tick_type="BidAsk",
                   value=sample, pair_request=rid)
