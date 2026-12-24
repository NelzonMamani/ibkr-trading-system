"""Maintain up to five research-only subscriptions inside a supervised release."""
from time import monotonic

from src.core.acquisition import AcquisitionDeadlineExceeded, checkpoint


def identities(rows):
    pairs = []
    for row in rows:
        symbol, cid = getattr(row, "symbol", None), getattr(row, "con_id", None)
        if (type(symbol) is str and symbol and symbol == symbol.strip().upper()
                and type(cid) is int and 0 < cid < 2**31-1 and (symbol, cid) not in pairs):
            pairs.append((symbol, cid))
    return {s: c for s, c in pairs if sum(x == s or y == c for x, y in pairs) == 1}


class PaperFocus:
    def __init__(self, release):
        self.release = release
        self.active = {}
        self.disabled = False
        self.until = {}
        self.started = {}
        self.retried = set()
        self.warned = set()
        self.blocked = set()

    def bindings(self, contracts):
        """Freeze ownership before the strategy emits any signals."""
        if self.disabled:
            return {}
        return {s: dict(con_id=c, request=t.reqId, epoch=t.volumeConnectionEpoch)
                for (s, c), t in self.active.items() if contracts.get(s) == c}

    def pin(self, symbol, con_id=None):
        if self.disabled:
            return
        # Preserve a study through its 120s timeout and a final quote interval.
        for key in self.active:
            if key[0] == symbol and (con_id is None or key[1] == con_id):
                self.until[key] = monotonic() + 125


    def refresh(self, rows):
        r = self.release
        if self.disabled or r.attempted or r.rejection or not r.scope or r.journal.failed or r.journal.closed:
            return
        client = r.scope[0]
        desired = list(identities(rows).items())[:5]
        try:
            if r._scope(client) != r.scope or client._ross_paper_journal is not r.journal:
                raise RuntimeError("scope changed")
            # Prioritise a focus rotation over replacing slow starts, then
            # recover at most one unconfirmed request per evaluation.
            can_replace = set(desired) - self.blocked == set(self.active)
            for key, ticker in tuple(self.active.items()):
                checkpoint()
                wanted = key in desired or self.until.get(key, 0) > monotonic()
                healthy = client.paper_focus_current(ticker)
                if wanted and healthy:
                    # Quiet prices by themselves are not a dead connection. Only
                    # replace a request which never produced a live two-sided book.
                    ready = (ticker.marketDataTypeConfirmed and ticker.marketDataType == 1
                             and "bid" in ticker.fieldReceivedAt and "ask" in ticker.fieldReceivedAt)
                    pinned = self.until.get(key, 0) > monotonic()
                    if ready or pinned or monotonic() - self.started[key] < 10 or key in self.retried:
                        from src.core.ross_paper_pairs import subscribe
                        subscribe(client, ticker, r.journal)
                    if ready or pinned or monotonic() - self.started[key] < 10:
                        continue
                    if key not in self.warned:
                        r.journal.record("FOCUS_STARTUP_TIMEOUT", symbol=key[0], con_id=key[1],
                                         request=ticker.reqId, epoch=r.scope[2])
                        self.warned.add(key)
                    if not can_replace or key in self.retried or key not in desired:
                        continue
                    can_replace = False
                    self.retried.add(key)
                    self.warned.discard(key)
                if not healthy:
                    # Do not loop on broker errors, delayed data or lost ownership.
                    self.blocked.add(key)
                    r.journal.record("FOCUS_INVALIDATED", symbol=key[0], con_id=key[1],
                                     request=ticker.reqId, epoch=r.scope[2])
                client.retire_paper_focus(ticker)
                del self.active[key]
                self.started.pop(key, None)
                if not wanted or not healthy:
                    self.until.pop(key, None)
                r.journal.record("FOCUS_RETIRED", epoch=r.scope[2], symbol=key[0], con_id=key[1], request=ticker.reqId)
            for key in desired:
                if len(self.active) >= 5:
                    break
                if key in self.blocked or any(k[0] == key[0] or k[1] == key[1] for k in self.active):
                    continue
                checkpoint()
                if r._scope(client) != r.scope or r.attempted or r.rejection:
                    raise RuntimeError("scope changed")
                ticker = client.open_paper_focus(*key, journal=r.journal, epoch=r.scope[2])
                self.active[key] = ticker
                self.started[key] = monotonic()
                r.journal.record("FOCUS_OPENED", symbol=key[0], con_id=key[1], request=ticker.reqId,
                                 epoch=r.scope[2])
        except AcquisitionDeadlineExceeded:
            raise
        except Exception as exc:
            # Do not retry uncertain subscriptions or interfere with order recovery.
            self.disabled = True
            r.journal.record("FOCUS_INTERRUPTED", error=type(exc).__name__)


def focus_evidence(rows, contracts):
    """Keep only contemporaneous scalar measurements, never headlines or account data."""
    from math import isfinite

    fields = ("last_price", "pct_change_resolved", "pct_change_qualification_usable",
              "volume", "premarket_volume", "rvol", "rvol_qualification_usable",
              "avg_volume_20d", "float_shares", "float_millions", "catalyst_present",
              "fresh_news_count", "halted")
    facts = {}
    for row in rows:
        symbol = getattr(row, "symbol", None)
        if symbol not in contracts or getattr(row, "con_id", None) != contracts[symbol]:
            continue
        point = {}
        for name in fields:
            value = getattr(row, name, None)
            point[name] = value if type(value) in (int, bool) or (type(value) is float and isfinite(value)) else None
        if symbol in facts and facts[symbol] != point:
            point = {"conflict": True}
        facts[symbol] = point
    return facts
