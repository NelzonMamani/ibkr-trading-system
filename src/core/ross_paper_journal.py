"""Local research telemetry only. No order methods or broker credentials."""
import atexit
from contextlib import contextmanager
from contextvars import ContextVar
import json
from datetime import datetime, timezone
from pathlib import Path
from queue import Queue, Full
from threading import Thread, Lock
from uuid import uuid4


current_journal = ContextVar("ross_paper_journal", default=None)


@contextmanager
def supervised_recording(folder):
    """One recorder owned by the operator, including failed Core construction."""
    if current_journal.get() is not None:
        raise RuntimeError("PAPER_RELEASE_RECORDING_ALREADY_ACTIVE")
    journal = PaperJournal(folder)
    token = current_journal.set(journal)
    try:
        yield journal
    except BaseException:
        journal.failed = True
        raise
    finally:
        current_journal.reset(token)
        journal.close()


class PaperJournal:
    def __init__(self, folder):
        self.run = uuid4().hex
        self.failed = False
        self.closed = False
        self.enqueue = Lock()
        self.executions = set()
        self.queue = Queue(maxsize=8192)
        directory = Path(folder)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = directory / f"ross-paper-{self.run}.jsonl"
        with self.path.open("x", encoding="utf8") as f:
            f.write(self.line("START", dict(schema=1)))
        self.worker = Thread(target=self.write, daemon=True)
        self.worker.start()
        atexit.register(self.close)

    def line(self, kind, data):
        return json.dumps(dict(run=self.run, mode="PAPER", event=kind,
                               received=datetime.now(timezone.utc).isoformat(), data=data),
                          allow_nan=False, default=str) + "\n"

    def record(self, kind, **data):
        # Timestamp and enqueue atomically across the strategy and IB callback threads.
        with self.enqueue:
            if self.failed or self.closed:
                return
            try:
                self.queue.put_nowait(self.line(kind, data))
            except (Full, ValueError, TypeError, OverflowError):
                self.failed = True

    def write(self):
        try:
            with self.path.open("a", encoding="utf8", buffering=1) as f:
                while True:
                    line = self.queue.get()
                    if line is None:
                        f.write(self.line("END", dict(incomplete=self.failed)))
                        return
                    f.write(line)
        except Exception:
            self.failed = True

    def close(self):
        with self.enqueue:
            if self.closed:
                return
            self.closed = True
        atexit.unregister(self.close)
        while self.worker.is_alive():
            try:
                self.queue.put(None, timeout=.1)
                break
            except Full:
                continue
        self.worker.join()

    def observe(self, event, account, con_id):
        # Callback evidence is provisional until joined to owned broker orders.
        try:
            if event.get("event_type") == "commissionReport" and event.get("execId") in self.executions:
                self.record("COMMISSION", execution_id=event["execId"], amount=event.get("commission"),
                            currency=getattr(event.get("commissionReport"), "currency", None))
                return
            contract = event.get("contract")
            if not con_id or getattr(contract, "conId", None) != con_id:
                return
            kind = event.get("event_type")
            if kind == "position" and event.get("account") == account:
                self.record("POSITION", con_id=con_id, quantity=event.get("position"))
            elif kind == "execDetails":
                ex = event.get("execution")
                if getattr(ex, "acctNumber", None) == account:
                    if ex.execId:
                        self.executions.add(ex.execId)
                    self.record("EXECUTION_OBSERVED", con_id=con_id, order_id=ex.orderId,
                                execution_id=ex.execId, side=ex.side, quantity=ex.shares, price=ex.price)
            elif kind == "openOrder":
                order = event.get("order")
                if getattr(order, "account", None) == account:
                    self.record("ORDER_OBSERVED", con_id=con_id, order_id=event.get("orderId"),
                                side=order.action, order_type=order.orderType, quantity=order.totalQuantity,
                                limit=order.lmtPrice, aux=order.auxPrice)
        except Exception:
            self.failed = True

    def quote(self, ticker, epoch, request, tick_type, field, value):
        """Capture original field clocks. Never synthesize a two-sided book."""
        try:
            self.record("QUOTE_FIELD", con_id=getattr(ticker.contract, "conId", None),
                        symbol=getattr(ticker.contract, "symbol", None), epoch=epoch,
                        request=request, tick_type=tick_type, field=field, value=value,
                        continuous=getattr(ticker, "rossFocus", False) is True,
                        interrupted=bool(getattr(ticker, "brokerErrors", None)
                                         or getattr(ticker, "_first_nonlive", False)),
                        received_at=ticker.fieldReceivedAt.get(field),
                        feed=getattr(ticker, "marketDataType", None),
                        confirmed=getattr(ticker, "marketDataTypeConfirmed", False),
                        feed_at=getattr(ticker, "marketDataTypeReceivedAt", None))
        except Exception:
            self.failed = True
