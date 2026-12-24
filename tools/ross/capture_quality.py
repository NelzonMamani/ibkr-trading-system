"""Explain unavailable selection and candle evidence without granting trading authority."""
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
import json


def instant(s):
    t = datetime.fromisoformat(s)
    if t.utcoffset() is None:
        raise ValueError("missing offset")
    return t


def selection(rows, evidence, epoch, *, context=None):
    refs = {}
    for e in evidence:
        if e["connection_epoch"] != epoch:
            continue
        key = e["symbol"], e["con_id"], e["request_id"], instant(e["frozen_utc"])
        refs[key] = None if key in refs else e
    counts = Counter()
    for r in rows:
        if r["lane"] != "E1_SELECTION" or r["symbol"] in ("SPY", "QQQ"):
            continue
        counts["decisions"] += 1
        key = r["symbol"], r["con_id"], r["request_id"], instant(r["decision_utc"])
        e = refs.get(key)
        if not e:
            counts["unbound_or_duplicate"] += 1
            continue
        if context is not None:
            counts.update(context(r, key[-1]))
        for k in ("volume", "float", "rvol"):
            counts[k + "_" + e.get(k + "_status", "UNKNOWN")] += 1
        counts["news_" + e["catalyst"]["status"]] += 1
        values = [n for n in (e.get("cached_float_by_source") or {}).values() if type(n) is int and n > 0]
        if values:
            counts["cached_float"] += 1
            if len(values) > 1 and min(values) <= 20000000 < max(values):
                counts["float_straddles_20m"] += 1
    return dict(counts)


class MinuteAudit:
    """Carry timestamped receipts across rotations. Never cross a reconnect or request."""
    def __init__(self):
        self.slots = defaultdict(dict)
        self.first = {}

    def review(self, journal):
        counts = Counter()
        for r in journal:
            if r["kind"] not in ("TRADES_5S", "REVIEW_BLOCKED"):
                continue
            key = r["connection_epoch"], r["request_id"], r["symbol"], r["con_id"]
            slots = self.slots[key]
            if r["kind"] == "TRADES_5S":
                start = int(r["start"])
                received = instant(r["received_utc"])
                self.first.setdefault(key, start)
                if start in slots:
                    slots[start] = None
                elif received.timestamp() >= start+5:
                    slots[start] = received, Decimal(str(r["volume"]))
                if len(slots) > 60:
                    del slots[min(slots)]
            elif r.get("detail") == "missing current 1m":
                end = int(instant(r["bar_close_utc"]).timestamp())//60*60
                by = instant(r["finished_utc"])
                data = [slots.get(i) for i in range(end-60, end, 5)]
                if any(not x or x[0] > by or x[1] < 0 for x in data):
                    counts["incomplete_or_ambiguous"] += 1
                    if self.first.get(key, end) > end-60:
                        counts["missing_stream_prefix"] += 1
                    else:
                        counts["missing_with_prior_stream"] += 1
                elif all(x[1] == 0 for x in data):
                    counts["complete_zero_volume"] += 1
                else:
                    counts["complete_with_volume"] += 1
        return dict(counts)


def decision_context(archive, meta):
    """Join independent historical and issuer evidence by receipt time, for study only."""
    from src.strategies.ross_momentum.volume_review import review, evidence_at
    from tools.ross.review_sessions import news_context
    from tools.ross.worker_review import workers, at_decision

    points = defaultdict(list)
    for point in review(archive)["points"]:
        points[point["symbol"], point["con_id"]].append(point)
    history = defaultdict(list)
    for h in json.loads(archive.read("history.json")):
        if h.get("kind") in ("news", "issuer"):
            history[h.get("symbol"), h.get("con_id")].append(h)
    report = workers(meta)

    def at(row, when):
        key = row["symbol"], row["con_id"]
        result = Counter()
        v = evidence_at(points[key], row, when)
        if v:
            result["closed_phase_volume"] += 1
            if v["phase_age_s"] < 120:
                result["phase_under_120s"] += 1
            if v.get("rvol") is not None:
                result["closed_rth_ratio"] += 1
                result["closed_rth_5x"] += int(v["at_least_5x"])
            elif v.get("phase_over_full_day_adv20") is not None:
                result["extended_phase_ratio"] += 1
        news = at_decision(report, row, when).get("news")
        if news:
            result["worker_" + news["review"]] += 1
        broker = news_context(history[key], when, meta["connection_epoch"], key)
        if broker:
            result["broker_news_context"] += 1
            result["broker_fresh"] += int(any(x["fresh_ids"] for x in broker))
            result["broker_issuer_match"] += int(any(x["issuer_matches"] for x in broker))
        return result
    return at


def quality(archive, minutes):
    def rows(name):
        with archive.open(name + ".jsonl") as f:
            yield from map(json.loads, f)
    names = archive.namelist()
    result = {}
    if "p01_evidence.jsonl" in names and "ross_tests.jsonl" in names:
        meta = json.loads(archive.read("metadata.json"))
        epoch = meta["connection_epoch"]
        context = decision_context(archive, meta) if "history.json" in names else None
        result["selection"] = selection(rows("ross_tests"), rows("p01_evidence"), epoch, context=context)
    if "focus_bars.jsonl" in names:
        result["missing_minutes"] = minutes.review(rows("focus_bars"))
    return result
