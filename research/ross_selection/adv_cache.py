"""Private persistent cache. Caller supplies exchange session dates and UTC closes."""
import sqlite3
from decimal import Decimal
from .engine1_rvol import stamp,daily_basis

class AdvCache:
    def __init__(self,path):
        self.db=sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS adv20_v1(
            symbol TEXT, contract INTEGER, dates TEXT, ready INTEGER, mean TEXT,
            PRIMARY KEY(symbol,contract,dates,ready,mean))""")

    def record(self,h,dates,close_us):
        # Exclude partial bars even when a later replay date would accept them.
        if stamp(h['requested_utc'])<close_us:return False
        basis=daily_basis(h,dates)
        if basis is None or basis[0]<stamp(h['requested_utc']):return False
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO adv20_v1 VALUES(?,?,?,?,?)',
                (h['symbol'],h['con_id'],','.join(sorted(dates)),basis[0],str(basis[1])))
        return True

    def lookup(self,symbol,contract,dates,frozen):
        return self.lookup_connection(self.db, symbol, contract, dates, frozen)

    @staticmethod
    def lookup_connection(db, symbol, contract, dates, frozen):
        """Use the same point-in-time rules on an existing read-only connection."""
        # Compare every estimate tied at the latest visible receipt. Equivalent
        # text forms (20, 20.0) must not hide a conflicting third estimate.
        rows=db.execute("""SELECT ready,mean FROM adv20_v1
            WHERE symbol=?1 AND contract=?2 AND dates=?3 AND ready=(
                SELECT MAX(ready) FROM adv20_v1
                WHERE symbol=?1 AND contract=?2 AND dates=?3 AND ready<=?4
            )""",
            (symbol,contract,','.join(sorted(dates)),frozen)).fetchall()
        means={Decimal(mean) for _,mean in rows}
        return (rows[0][0],means.pop()) if len(means)==1 else None

    def close(self):
        self.db.close()

class HistoryPreloader:
    """Call on a background worker with its own AdvCache connection.
    fetch(symbol, contract) uses the caller's paced historical data adapter.
    All time values are UTC microseconds. A tick attempts at most one request.
    """
    def __init__(self,cache,fetch):
        self.cache=cache
        self.fetch=fetch
        self.pending={}

    def enqueue(self,instruments,dates,close_us):
        for symbol,contract in instruments:
            self.pending.setdefault((symbol,contract,tuple(sorted(dates)),close_us),(0,0))

    def tick(self,now):
        for k,(due,n) in list(self.pending.items()):
            symbol,contract,dates,close=k
            if now<max(due,close):continue
            if self.cache.lookup(symbol,contract,dates,now):
                del self.pending[k]
                continue
            try:
                h=self.fetch(symbol,contract)
                if (h and h.get('symbol')==symbol and h.get('con_id')==contract
                    and self.cache.record(h,dates,close)):
                    del self.pending[k]
                    return 'stored'
            except (TimeoutError,ConnectionError):
                pass
            if n>=2:
                del self.pending[k]
                return 'exhausted'
            self.pending[k]=(now+(30 if n==0 else 120)*1000000,n+1)
            return 'retry'
        return 'idle'
