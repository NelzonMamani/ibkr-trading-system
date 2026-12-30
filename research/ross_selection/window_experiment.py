"""Offline age and receipt-time experiment with a fictitious headline."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research.ross_selection.engine1_news import News


def window_experiment():
    source = News()
    start = datetime(2026, 1, 5, 14, tzinfo=timezone.utc)
    arrived = start + timedelta(seconds=30)
    article = {
        "evidence_id": "sample-a",
        "headline": "Sample Systems launches AI platform",
        "published_at": start.isoformat(),
        "fetched_at": arrived.isoformat(),
    }
    source.add(dict(symbol="TEST", con_id=11, issuer="Sample Systems Inc",
                    batch_received=arrived.isoformat(), received_utc=arrived.isoformat(),
                    headlines=[article, article.copy()]))
    print("age_hours,window_hours,status,relevance")
    for age in (0, 1, 6, 12, 24, 48, 49):
        now = start + timedelta(hours=age)
        for window in (6, 12, 24, 48):
            reason, ids, score = source.evaluate("TEST", 11, now, hours=window)
            eligible = arrived <= now <= start + timedelta(hours=window)
            if eligible != (reason == "LEAD") or ids != (["sample-a"] if eligible else []):
                raise ValueError("Unexpected as-of decision")
            if abs(score - (2 ** (-age / 12) if eligible else 0)) > 1e-12:
                raise ValueError("Unexpected relevance")
            print(f"{age},{window},{reason},{score:.5f}")


if __name__ == "__main__":
    window_experiment()
