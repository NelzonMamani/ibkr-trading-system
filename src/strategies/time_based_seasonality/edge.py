"""Chronological, long-side seasonal edge screen using matched control windows.

The caller supplies point-in-time endpoints on the same instrument, preselected
control windows, and the total number of candidate variants searched. Statistical
validity depends on the matched controls and independence of year-level signs.
"""
from dataclasses import dataclass
from datetime import datetime
from math import comb, isfinite
from statistics import fmean
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class ReturnWindow:
    start: datetime
    end: datetime
    entry: float
    exit: float
    known_at: datetime


@dataclass(frozen=True)
class MatchedOccurrence:
    event: ReturnWindow
    control: ReturnWindow


@dataclass(frozen=True)
class SeasonalStudy:
    con_id: int
    variant: str
    registered_at: datetime
    holdout_from: datetime
    training: tuple[MatchedOccurrence, ...]
    holdout: tuple[MatchedOccurrence, ...]
    tested_variants: int
    round_trip_cost_bps: float


@dataclass(frozen=True)
class EdgeVerdict:
    qualified: bool
    reason: str
    train_years: int = 0
    holdout_years: int = 0
    train_mean_net: float | None = None
    holdout_mean_net: float | None = None
    adjusted_p: float | None = None


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _window(row, cutoff):
    return (isinstance(row, ReturnWindow)
            and all(_aware(t) for t in (row.start, row.end, row.known_at))
            and row.start < row.end <= row.known_at <= cutoff
            and all(type(p) in (float, int) and isfinite(p) and p > 0 for p in (row.entry, row.exit)))


def _annual(rows, cost):
    annual = {}
    for pair in rows:
        net = pair.event.exit / pair.event.entry - 1 - cost
        control_return = pair.control.exit / pair.control.entry - 1
        if not isfinite(net) or not isfinite(net-control_return):
            return None
        year = pair.event.start.astimezone(ZoneInfo("America/New_York")).year
        annual.setdefault(year, []).append((net, net-control_return))
    return {year: (fmean(row[0] for row in samples), fmean(row[1] for row in samples))
            for year, samples in annual.items()}


def qualify_edge(study, *, as_of, con_id, variant):
    """Deduct round-trip costs from event returns and compare with gross controls.

    Require profitability and outperformance in the training and holdout sets.
    Give each year equal weight. Apply a one-sided sign test to out-of-sample
    annual excess returns and Bonferroni-adjust for all variants searched.
    """
    if (not isinstance(study, SeasonalStudy) or type(con_id) is not int or con_id <= 0
            or type(study.con_id) is not int or study.con_id != con_id
            or not isinstance(variant, str) or not variant.strip() or study.variant != variant
            or not all(_aware(t) for t in (as_of, study.registered_at, study.holdout_from))
            or not study.registered_at <= study.holdout_from < as_of
            or type(study.tested_variants) is not int or study.tested_variants <= 0
            or type(study.round_trip_cost_bps) not in (int, float)
            or not isfinite(study.round_trip_cost_bps) or not 0 <= study.round_trip_cost_bps < 10000):
        return EdgeVerdict(False, "INVALID_STUDY")
    windows = []
    for rows, is_holdout in ((study.training, False), (study.holdout, True)):
        if not isinstance(rows, tuple):
            return EdgeVerdict(False, "INVALID_WINDOWS")
        cutoff = as_of if is_holdout else study.registered_at
        for pair in rows:
            if not isinstance(pair, MatchedOccurrence):
                return EdgeVerdict(False, "INVALID_WINDOWS")
            for row in (pair.event, pair.control):
                if not _window(row, cutoff) or (is_holdout and row.start < study.holdout_from):
                    return EdgeVerdict(False, "INVALID_WINDOWS")
                windows.append((row.start, row.end))
            if pair.control.end - pair.control.start != pair.event.end - pair.event.start:
                return EdgeVerdict(False, "UNMATCHED_DURATION")
    windows.sort()
    if any(a[1] > b[0] for a, b in zip(windows, windows[1:])):
        return EdgeVerdict(False, "OVERLAPPING_WINDOWS")
    train = _annual(study.training, study.round_trip_cost_bps / 10000)
    holdout = _annual(study.holdout, study.round_trip_cost_bps / 10000)
    if train is None or holdout is None:
        return EdgeVerdict(False, "INVALID_RETURN")
    if len(train) < 5 or len(holdout) < 6 or train.keys() & holdout.keys():
        return EdgeVerdict(False, "INSUFFICIENT_DISTINCT_YEARS", len(train), len(holdout))
    train_net, train_excess = map(fmean, zip(*train.values()))
    hold_net, hold_excess = map(fmean, zip(*holdout.values()))
    nonzero = [spread for _, spread in holdout.values() if spread != 0]
    positives = sum(spread > 0 for spread in nonzero)
    count = len(nonzero)
    p = sum(comb(count, k) for k in range(positives, count + 1)) / (2 ** count)
    adjusted = min(1., p * study.tested_variants)
    qualifies = min(train_net, train_excess, hold_net, hold_excess) > 0 and adjusted <= .05
    reason = "QUALIFIED" if qualifies else "EDGE_UNCONFIRMED"
    return EdgeVerdict(qualifies, reason, len(train), len(holdout), train_net, hold_net, adjusted)


def _window_profile(start, end):
    """Match NY entry/exit clocks and number of intervening calendar nights."""
    ny = ZoneInfo("America/New_York")
    a, b = start.astimezone(ny), end.astimezone(ny)
    return a.time(), b.time(), (b.date() - a.date()).days


def match_trade_window(study, *, start, end, calendar_rule=None):
    """Require historical returns to use the proposed session-clock holding period.

    For date-only hypotheses with verifiable civil-date boundaries, require each
    event to be inside its calendar condition and each control to be outside.
    Exchange ordinals and event-release memberships require separate historical
    exchange/event receipts from the study producer.
    """
    if (not isinstance(study, SeasonalStudy) or not _aware(start) or not _aware(end)
            or start >= end or not study.training or not study.holdout):
        return False
    profile = _window_profile(start, end)
    name = getattr(calendar_rule, "name", None)
    value = getattr(calendar_rule, "value", None)
    if calendar_rule is not None and not isinstance(name, str):
        return False

    def calendar_member(stamp):
        day = stamp.astimezone(ZoneInfo("America/New_York")).date()
        if name == "WEEKDAY":
            return day.weekday() == value
        if name in {"MONTH_OF_YEAR", "JANUARY"}:
            return day.month == (1 if name == "JANUARY" else value)
        if name in {"FIRST_HALF_MONTH", "SECOND_HALF_MONTH"}:
            return (day.day <= 15) == (name == "FIRST_HALF_MONTH")
        if name == "SUMMER_MAY_OCT":
            return 5 <= day.month <= 10
        if name == "HALLOWEEN_NOV_APR":
            return day.month < 5 or day.month > 10
        return None

    for rows in (study.training, study.holdout):
        for pair in rows:
            if not isinstance(pair, MatchedOccurrence):
                return False
            for window in (pair.event, pair.control):
                if (not isinstance(window, ReturnWindow)
                        or not _aware(window.start) or not _aware(window.end)
                        or window.start >= window.end or _window_profile(window.start, window.end) != profile):
                    return False
            if calendar_member(pair.event.start) is False or calendar_member(pair.control.start) is True:
                return False
    return True
