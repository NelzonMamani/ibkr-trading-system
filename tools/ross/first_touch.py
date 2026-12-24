"""Causal first observed bid thresholds. No implied fills or forecast accuracy."""
from collections import Counter
from decimal import Decimal


class FirstTouch:
    def __init__(self, entered, ask, stop, silence=2):
        if not 0 < stop < ask or entered.utcoffset() is None or silence <= 0:
            raise ValueError("invalid study anchor")
        self.entered = self.previous = entered
        self.ask, self.stop, self.silence = ask, stop, silence
        self.results = {}
        self.last = 0
        self.gap = None
        self.first_bid_s = None
        self.count = 0

    def bid(self, received, cents):
        if received <= self.previous or self.gap is not None:
            return
        bid = Decimal(str(cents))
        if not bid.is_finite() or bid <= 0:
            return
        seconds = (received-self.entered).total_seconds()
        if self.first_bid_s is None:
            self.first_bid_s = seconds
        delta = (received-self.previous).total_seconds()
        if delta > self.silence:
            self.gap = dict(after_s=self.last, duration_s=delta)
            return
        self.count += 1
        self.previous, self.last = received, seconds
        for target in (1, 2, 3):
            if target in self.results:
                continue
            if bid <= self.stop or bid >= self.ask + target*(self.ask-self.stop):
                self.results[target] = dict(state="STOP" if bid <= self.stop else "TARGET",
                                            seconds=seconds, bid_cents=str(bid))

    def snapshot(self):
        horizons = {}
        for horizon in (10, 30, 60, 120):
            levels = {}
            for target in (1, 2, 3):
                hit = self.results.get(target)
                if hit and hit["seconds"] <= horizon:
                    detail = hit
                elif self.last >= horizon:
                    detail = dict(state="NO_TOUCH")
                elif self.gap:
                    detail = dict(state="GAPPED")
                else:
                    detail = dict(state="CENSORED")
                levels[str(target)] = detail
            horizons[str(horizon)] = levels
        return dict(horizons=horizons, silence_limit_s=self.silence, first_gap=self.gap,
                    first_bid_s=self.first_bid_s,
                    initial_coverage=("TIMELY" if self.count else "LATE" if self.gap else "UNOBSERVED"),
                    valid_bids=self.count, execution_allowed=False, fill_inferred=False)


def aggregate(studies):
    return {str(h): {str(t): dict(Counter(s["horizons"][str(h)][str(t)]["state"]
                                        for s in studies)) for t in (1, 2, 3)}
            for h in (10,30,60,120)}


def archive_study(paths):
    from io import BytesIO
    from zipfile import ZipFile
    from tools.ross.review_sessions import ordered_archives
    from src.strategies.ross_momentum.observation_management import review_intrabar
    from src.strategies.ross_momentum.observation_replay import stamp

    from tools.ross.capture_quality import MinuteAudit, quality
    minutes = MinuteAudit()
    diagnostics = {}
    seen, rows = set(), []
    archives = ordered_archives(paths)
    for _, digest, raw in archives:
        trackers = {}

        def observe(key, first, stop, tick):
            if key not in trackers:
                trackers[key] = [FirstTouch(first[0], first[2], stop, n) for n in (1, 2)]
            for tracker in trackers[key]:
                tracker.bid(tick[0], tick[1])

        with ZipFile(BytesIO(raw)) as archive:
            diagnostics[digest] = quality(archive, minutes)
            report = review_intrabar(archive, observe=observe)
        for row in report["comparisons"]:
            key = row["symbol"], row["con_id"]
            if key[0] in ("SPY", "QQQ") or row["state"] == "ENTRY_BLOCKED":
                continue
            when = stamp(row["entry_utc"])
            if (key[1],when) in seen:
                raise ValueError("repeated entry")
            seen.add((key[1],when))
            fixed = row["policies"]["FIXED_2R"]
            if key not in trackers:
                trackers[key] = [FirstTouch(when, fixed["ask_cents"], fixed["stop_cents"], n)
                                 for n in (1,2)]
            rows.append(dict(recording=digest, symbol=key[0], con_id=key[1], entry=row["entry_utc"],
                             studies={str(t.silence): t.snapshot() for t in trackers[key]}))
    return dict(windows=len(archives), entries=len(rows), rows=rows, execution_allowed=False,
                diagnostics=diagnostics,
                initial_coverage={n:dict(Counter(r["studies"][n]["initial_coverage"] for r in rows))
                                  for n in ("1","2")},
                summary={n:aggregate([r["studies"][n] for r in rows]) for n in ("1","2")})
