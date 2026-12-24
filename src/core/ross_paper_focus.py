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

    def pin(self, symbol):
        # Preserve a study through its 120s timeout and a final quote interval.
        for key in self.active:
            if key[0] == symbol:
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
            for key, ticker in tuple(self.active.items()):
                checkpoint()
                if (key in desired or self.until.get(key, 0) > monotonic()) and client.paper_focus_current(ticker):
                    continue
                client.retire_paper_focus(ticker)
                del self.active[key]
                self.until.pop(key, None)
                r.journal.record("FOCUS_RETIRED", symbol=key[0], con_id=key[1], request=ticker.reqId)
            for key in desired:
                if len(self.active) >= 5:
                    break
                if any(k[0] == key[0] or k[1] == key[1] for k in self.active):
                    continue
                checkpoint()
                if r._scope(client) != r.scope or r.attempted or r.rejection:
                    raise RuntimeError("scope changed")
                ticker = client.open_paper_focus(*key, journal=r.journal, epoch=r.scope[2])
                self.active[key] = ticker
                r.journal.record("FOCUS_OPENED", symbol=key[0], con_id=key[1], request=ticker.reqId,
                                 epoch=r.scope[2])
        except AcquisitionDeadlineExceeded:
            raise
        except Exception as exc:
            # Do not retry uncertain subscriptions or interfere with order recovery.
            self.disabled = True
            r.journal.record("FOCUS_INTERRUPTED", error=type(exc).__name__)
