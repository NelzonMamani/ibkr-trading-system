"""The P01 two-sided entry clock. No provider, environment or execution authority."""
from datetime import datetime, timezone

MAX_SIDE_AGE = 2.0


def book_rejection(bid_at, ask_at, now):
    """A print, volume update or fresh opposite side cannot renew a price."""
    try:
        stamps = []
        for value in (bid_at, ask_at, now):
            if isinstance(value, str):
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if not isinstance(value, datetime) or value.utcoffset() is None:
                return "MD_TIMESTAMP_UNKNOWN"
            stamps.append(value.astimezone(timezone.utc))
        bid, ask, clock = stamps
        if max(bid, ask) > clock:
            return "MD_TIMESTAMP_FUTURE"
        if (clock - min(bid, ask)).total_seconds() > MAX_SIDE_AGE:
            return "MD_STALE"
    except (TypeError, ValueError, OverflowError):
        return "MD_TIMESTAMP_UNKNOWN"
    return None
