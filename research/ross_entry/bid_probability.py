"""Offline probability of a lower bid on the first eligible quote after 500 ms.

Use one receipt-ordered tape per contract and session, with UTC microseconds,
integer cents and positive displayed sizes. Build signals from decision prefixes
and label them separately on the complete tapes. Fit on prior UTC days only.
The estimate concerns a quoted price. It does not model fills or profitability.
"""

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timezone
from math import isfinite, log1p
from operator import itemgetter
from statistics import median

from .reentry import _usable
from .selection import M

_RECEIVED = itemgetter(0)
_DELAY = M // 2


def _day(at):
    return datetime.fromtimestamp(at // M, timezone.utc).date()


def _book(quotes, at):
    i = bisect_right(quotes, at, key=_RECEIVED) - 1
    if i < 0:
        return None
    row = quotes[i]
    if (len(row) != 10 or not _usable(row) or row[1] <= 0
            or at - row[0] > _DELAY or at - row[1] > 2 * M
            or (i and quotes[i - 1][0] >= row[0])):
        return None
    return row


def _imbalance(row):
    return (row[6] - row[7]) / (row[6] + row[7])


def _mid(row):
    return (row[4] + row[5]) / 2


def _flow(u, v):
    # At unchanged prices measure the size change. At price changes
    # include newly displayed or withdrawn depth on the affected side.
    return ((v[4] >= u[4]) * v[6] - (v[4] <= u[4]) * u[6]
            - (v[5] <= u[5]) * v[7] + (v[5] >= u[5]) * u[7]) / (
                sum(u[6:8]) + sum(v[6:8]))


@dataclass(frozen=True, slots=True)
class Signal:
    at: int
    bid: int
    values: tuple[float, ...]

    def __post_init__(self):
        if (type(self.at) is not int or self.at <= 0 or type(self.bid) is not int
                or self.bid <= 0 or len(self.values) != 16
                or not all(isfinite(v) for v in self.values)):
            raise ValueError("invalid signal")


def signal(quotes, at):
    """Sample a six-second decision prefix at 250 ms intervals."""
    if type(at) is not int or at <= 0:
        raise ValueError("invalid decision time")
    last = _book(quotes, at)
    if last is None:
        return None
    rows = []
    for t in range(at - 6 * M, at + 1, M // 4):
        row = _book(quotes, t)
        if row is None or row[2:4] != last[2:4]:
            continue
        if rows and row[1] < rows[-1][1]:
            return None
        rows.append(row)
    if len(rows) < 6 or len({r[0] for r in rows}) < 4:
        return None

    old, recent, tail = rows[:-4], rows[-4:], rows[-9:]
    bid, ask, buys, sells = last[4:8]
    spread = ask - bid
    bids = [r[4] for r in rows]
    mid = median(map(_mid, recent))
    return Signal(at, bid, (
        spread, spread - median(r[5] - r[4] for r in old),
        (at - last[0]) / M, (at - last[1]) / M, log1p(buys + sells),
        _imbalance(last), median(map(_imbalance, recent)), median(map(_imbalance, old)),
        .5 * spread * _imbalance(last), bid - max(bids),
        mid - median(map(_mid, old)), _mid(last) - mid,
        sum(_flow(u, v) for u, v in zip(tail, tail[1:])), max(bids) - min(bids),
        bid - median(r[4] for r in old), ask - median(r[5] for r in old),
    ))


@dataclass(frozen=True, slots=True)
class Label:
    source: int
    available: int
    declined: bool


def label(quotes, x):
    """Return None if either clock, stream continuity or quote quality fails."""
    prev = _book(quotes, x.at)
    if prev is None or prev[4] != x.bid:
        raise ValueError("inconsistent decision quote")
    target = x.at + _DELAY
    for i in range(bisect_right(quotes, x.at, key=_RECEIVED), len(quotes)):
        row = quotes[i]
        if (len(row) != 10 or not _usable(row) or row[0] > target + 2 * M
                or not 0 < row[0] - prev[0] <= 2 * M or row[1] < prev[1]
                or row[2:4] != prev[2:4]
                or (i + 1 < len(quotes) and quotes[i + 1][0] == row[0])):
            return None
        if row[1] >= target:
            return Label(row[1], row[0], row[4] < x.bid)
        prev = row
    return None


class BidRisk:
    """Fit on ordered (signal, label) pairs. Only fitting needs scikit-learn."""

    def __init__(self, boundary: date, records):
        if type(boundary) is not date:
            raise ValueError("a calendar date is required")
        self.boundary = boundary
        features, targets = [], []
        for x, y in records:
            if x is None or y is None or _day(x.at) >= boundary:
                continue
            if (type(y.available) is not int or type(y.source) is not int
                    or type(y.declined) is not bool
                    or not x.at + _DELAY <= y.source <= y.available <= x.at + _DELAY + 2 * M):
                raise ValueError("inconsistent label")
            if _day(y.available) < boundary:
                features.append(x.values)
                targets.append(y.declined)
        self.count = len(targets)
        self._model = None
        if self.count >= 500 and len(set(targets)) == 2:
            from sklearn.ensemble import HistGradientBoostingClassifier

            self._model = HistGradientBoostingClassifier(
                max_iter=75, max_leaf_nodes=9, learning_rate=.07, min_samples_leaf=80,
                early_stopping=False, random_state=0, l2_regularization=2.,
            ).fit(features, targets)

    def batch(self, signals):
        """Return probabilities in input order, abstaining on insufficient history."""
        signals = list(signals)
        if any(_day(x.at) < self.boundary for x in signals):
            raise ValueError("forecast precedes training cutoff")
        if self._model is None or not signals:
            return [None] * len(signals)
        return self._model.predict_proba([x.values for x in signals])[:, 1].tolist()

    def estimate(self, x):
        return self.batch([x])[0]
