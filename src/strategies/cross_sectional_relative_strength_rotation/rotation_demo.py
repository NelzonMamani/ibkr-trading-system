"""Fictitious weekday-only data for the offline P16 CLI."""
from datetime import datetime, timedelta, timezone

from .portfolio import RotationQuote
from .rotation_replay import RotationSnapshot


def demo_snapshots():
    # A fictitious weekday-only calendar and two invented price paths.
    sessions = []
    start = datetime(2026, 8, 24, 20, tzinfo=timezone.utc)
    for i in range(75):
        day = start + timedelta(days=i)
        if day.weekday() < 5:
            sessions.append(day)
    left = tuple(100+i if i <= 25 else 125-(i-25) for i in range(len(sessions)))
    right = tuple(100-i/2 if i <= 25 else 87.5+(i-25) for i in range(len(sessions)))
    for i in (27, 49):
        stamp = sessions[i+1] - timedelta(hours=5)
        filled = stamp + timedelta(seconds=2)
        quotes = tuple(RotationQuote(cid, filled, path[i]-.05, path[i]+.05, 1000, 1000)
                       for cid, path in ((101, left), (102, right)))
        yield RotationSnapshot(tuple(sessions[:i+1]), {101: left[:i+1], 102: right[:i+1]},
                               frozenset((101,102)), start, sessions[i], stamp, filled, quotes)
