"""Read-only Ross preparation. No exchange eligibility or order decisions."""
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import RLock
from time import monotonic
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")


def _valid(symbol):
    return (isinstance(symbol, str) and symbol not in {"SPY", "QQQ"}
            and re.fullmatch(r"[A-Z][A-Z0-9]{0,5}(?:[.-][A-Z])?", symbol))


class RossPreparation:
    """Keep rank history separate from executable candidates and quote timestamps."""

    def __init__(self, path=Path("data/prep/ross_continuity.json"), *,
                 holidays=(), half_days=(), early_close=time(13)):
        self.path = path
        self.holidays = holidays
        self.half_days = half_days
        self.early_close = early_close
        self._lock = RLock()
        self._phase = None
        self._rows = {}
        self._dirty = False
        self._retry_at = 0.0
        self._retry_delay = 1.0
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(rows, dict):
            for symbol, row in rows.items():
                if _valid(symbol) and isinstance(row, list) and len(row) == 3:
                    try:
                        day = date.fromisoformat(row[0])
                        if all(type(x) is int and 0 <= x <= 150 for x in row[1:]):
                            self._rows[symbol] = (day, *row[1:])
                    except (TypeError, ValueError):
                        continue

    def _business(self, day):
        return day.weekday() < 5 and day not in self.holidays

    def _close(self, day):
        return datetime.combine(day, self.early_close if day in self.half_days else time(16), NY)

    def _window(self, now):
        local = now.astimezone(NY)
        day = local.date()
        if self._business(day):
            if time(3, 50) <= local.time() < self._close(day).time():
                return None
        deadline = day + timedelta(days=int(local.time() >= time(3, 50)))
        while not self._business(deadline):
            deadline += timedelta(days=1)
        return datetime.combine(deadline, time(3, 50), NY)

    def entering_window(self, now):
        deadline = self._window(now)
        changed = deadline != self._phase
        self._phase = deadline
        return changed and deadline is not None

    def _recent(self, today):
        return dict(sorted(
            ((s, r) for s, r in self._rows.items() if 0 <= (today-r[0]).days < 7),
            key=lambda item: (item[1][1], -item[1][0].toordinal(), item[1][2], item[0]),
        )[:150])

    def observe(self, now, ranked, watch, focus):
        local = now.astimezone(NY)
        day = local.date()
        if not self._business(day) or not time(4) <= local.time() < time(20):
            return
        with self._lock:
            old = self._rows.copy()
            for tier, symbols in enumerate((focus[:5], watch[:15], ranked[:50])):
                for rank, symbol in enumerate(symbols):
                    if _valid(symbol):
                        prior = self._rows.get(symbol)
                        row = (day, tier, rank)
                        self._rows[symbol] = min(row, prior) if prior and prior[0] == day else row
            self._rows = self._recent(day)
            self._dirty |= old != self._rows
            self._flush_locked()

    def _flush_locked(self):
        """Retry transient storage failures even when rankings stop changing."""
        if not self._dirty or monotonic() < self._retry_at:
            return
        temp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile("w", dir=self.path.parent, delete=False) as out:
                temp = Path(out.name)
                json.dump(self._rows, out, default=str)
            temp.replace(self.path)
        except OSError as exc:
            self._retry_at = monotonic() + self._retry_delay
            self._retry_delay = min(60.0, self._retry_delay * 2)
            print(f"[ROSS][PREP] continuity persistence failed {exc}")
            if temp:
                try:
                    temp.unlink(missing_ok=True)
                except OSError as cleanup:
                    print(f"[ROSS][PREP] temporary cleanup failed {cleanup}")
        else:
            self._dirty = False
            self._retry_delay = 1.0

    def prepare(self, now, configured, worker_factory):
        deadline = self._window(now)
        if deadline is None:
            return configured
        today = now.astimezone(NY).date()
        with self._lock:
            self._flush_locked()
            rows = self._recent(today)
        names = list(dict.fromkeys([*rows, *(s for s in configured if _valid(s))]))[:150]
        if not names:
            return configured
        worker = worker_factory()
        for symbol in names:
            cutoff = now.timestamp() - 4 * 86400
            if symbol in rows:
                day, tier, _ = rows[symbol]
                if tier < 2:
                    cutoff = max(cutoff, self._close(day).timestamp())
            worker.enqueue_preparation(symbol, cutoff, deadline.timestamp())
        # Only established watch names are added to scheduled preparation.
        watch = [s for s, (_, tier, _) in rows.items() if tier < 2][:15]
        return list(dict.fromkeys([*watch, *configured]))
