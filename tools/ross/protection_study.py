"""Retrospective bid experiments. No broker permissions or inferred fills."""
from decimal import Decimal

from src.strategies.ross_momentum.setup_progress import _sample


def frame_warning(bars, at):
    """Last fully closed exchange-aligned frames available at the decision."""
    frames = {}
    for width in (10, 60, 300):
        end = int(at.timestamp()) // width * width
        active = []
        for start in range(end-width, end, 5):
            row = bars.get(start)
            sample = _sample(row, start) if row else None
            if not sample or sample[2] > at:
                active = []
                break
            if sample[1]:
                active.append(sample[0])
        if not active:
            frames[str(width)] = None
            continue
        opening, close = active[0][0], active[-1][-1]
        high, low = max(x[1] for x in active), min(x[2] for x in active)
        frames[str(width)] = dict(red=close < opening, lower_half=2*close < high+low,
                                  end=end, close_cents=float(close))
    state = "UNAVAILABLE"
    if all(frames.values()):
        weak = [k for k, f in frames.items() if f["red"] and f["lower_half"]]
        state = "REVERSAL_WARNING" if "10" in weak and len(weak) >= 2 else "NO_WARNING"
    return dict(frames=frames, state=state, execution_allowed=False)


def experiments(entered, ask, stop, trigger, bids, horizon=120):
    """One-share comparisons except the two-share scale-out, normalized per share."""
    risk = ask-stop
    if risk <= 0 or horizon not in (30, 60, 120):
        raise ValueError("invalid comparison")
    bids = tuple(bids)
    rows = {}
    for name, activation in (("BE_HALF", 1), ("BE_ONE", 2), ("BE_ONE_HALF", 3),
                             ("HALF_OFF_AT_ONE", 2), ("FAILED_BREAK", 0)):
        partial = name == "HALF_OFF_AT_ONE"
        active, prior, gap, below = stop, entered, 0, None
        realized, armed, warning = None, None, None
        result = dict(state="INCOMPLETE", gross_cents=None)
        for now, raw in bids:
            price = Decimal(str(raw))
            if now <= entered or now < prior or not price.is_finite() or price <= 0:
                raise ValueError("invalid callback")
            age = (now-entered).total_seconds()
            if age > horizon+30:
                break
            delta = (now-prior).total_seconds()
            prior, gap = now, max(delta, gap)
            if price <= active:
                reason = "BREAKEVEN_BREACH" if armed is not None else "INITIAL_STOP"
            elif age >= horizon:
                reason = "TIMEOUT"
            elif price >= ask+2*risk:
                reason = "TARGET"
            elif not activation:
                if gap > 2 or age > 10 or trigger is None or price >= trigger:
                    below = None
                    continue
                if below is None:
                    below = age
                    continue
                if age <= below:
                    continue
                warning = age
                reason = "FAILED_BREAK"
            else:
                if armed is None and (price-ask)*2 >= risk*activation:
                    armed, active = age, ask
                    if partial:
                        realized = price-ask
                continue
            gross = price-ask
            if realized is not None:
                gross = (gross+realized)/2
            result = dict(state="GAPPED" if gap>2 else "OBSERVED", reason=reason,
                          seconds=age, gross_cents=float(gross), exit_bid=float(price))
            break
        rows[name] = dict(result, armed_s=armed, warning_s=warning, raises=int(armed is not None),
                          shares=2 if partial else 1, max_gap_s=gap,
                          first_leg_cents=float(realized) if realized is not None else None,
                          execution_allowed=False)
    return rows


def downside_check(entry, ask, stop, bids):
    """Did the bid lose half an R against entry within 30s? No interpolation."""
    last = entry
    for at, bid in bids:
        if (at-last).total_seconds() > 2:
            return "GAPPED"
        age = (at-entry).total_seconds()
        if age <= 30 and 2*(ask-bid) >= ask-stop:
            return "ADVERSE"
        if age >= 30:
            return "CLEAR"
        last = at
    return "CENSORED"


def chart_outcomes(bars, at):
    """Compare a warning with the next six whole 5s candles after review.
    Descriptive downside pressure, never infer a bid or an entry from trades.
    """
    import math
    start = math.ceil(at.timestamp()/5)*5
    future = []
    for t in range(start,start+30,5):
        r = bars.get(t)
        sample = _sample(r,t) if r else None
        if not sample:
            return "GAPPED"
        if sample[1]:
            future.append(sample[0])
    if not future:
        return "IDLE"
    return "DOWN" if future[-1][3] < future[0][0] else "FLAT_OR_UP"


def pressure_review(paths):
    from collections import defaultdict, Counter
    from io import BytesIO
    import json
    from zipfile import ZipFile
    from tools.ross.review_sessions import ordered_archives
    from src.strategies.ross_momentum.observation_replay import stamp

    counts = defaultdict(Counter)
    data, decisions = defaultdict(dict), {}
    for _, _, raw in ordered_archives(paths):
        with ZipFile(BytesIO(raw)) as z:
            meta = json.loads(z.read("metadata.json"))
            if meta.get("execution_allowed") is not False:
                raise ValueError("expected read-only archive")
            for r in map(json.loads,z.open("focus_bars.jsonl")):
                if r["kind"] not in ("TRADES_5S","CHART_REVIEW") or r["symbol"] in ("SPY","QQQ"):
                    continue
                if r["connection_epoch"] != meta["connection_epoch"]:
                    raise ValueError("unbound stream")
                key = tuple(r[k] for k in ("connection_epoch","request_id","symbol","con_id"))
                if r["kind"]=="TRADES_5S":
                    t = int(r["start"])
                    data[key][t] = r if t not in data[key] else None
                else:
                    decisions.setdefault((key,r["bar_close_utc"]),stamp(r["finished_utc"]))
    for (key,close),at in decisions.items():
        if not 0 <= (at-stamp(close)).total_seconds() < 10:
            continue
        state = frame_warning(data[key],at)["state"]
        counts[state][chart_outcomes(data[key],at)] += 1
    return dict(execution_allowed=False,counts={k:dict(v) for k,v in counts.items()})


def opening_probe(entered, entry_bid, ask, stop, trigger, bids):
    """First ten seconds of a long SIM. Require a defended level before declaring failure."""
    from src.market_data.ross_book_clock import MAX_SIDE_AGE

    defended = entry_bid >= trigger
    below = first = None
    prior = gap = 0.0
    state = "BELOW_TRIGGER_ENTRY" if ask < trigger else None
    decision = price_at_exit = None
    for now, value in bids:
        age = (now-entered).total_seconds()
        if age > 10:
            break
        price = Decimal(str(value))
        if age <= 0 or age < prior or not price.is_finite() or price <= 0:
            raise ValueError("invalid opening bid")
        if first is None:
            first = age
        gap = max(gap, age-prior)
        prior = age
        if state:
            continue
        if gap > MAX_SIDE_AGE:
            state = "COVERAGE_LOST"
        elif price <= stop:
            state = "INITIAL_STOP"
        elif price >= ask + 2*(ask-stop):
            state = "TARGET"
        elif price >= trigger:
            defended, below = True, None
        elif defended:
            if below is None:
                below = age
            elif age > below:
                state = "CONFIRMED_FAILURE"
        if state:
            decision = age
            if state != "COVERAGE_LOST":
                price_at_exit = float(price)
                break
    if state is None:
        gap = max(gap, 10-prior)
        state = ("INSUFFICIENT_COVERAGE" if gap > MAX_SIDE_AGE else
                 "NO_FAILURE" if defended else "NEVER_CONFIRMED")
    return dict(state=state, first_bid_s=first, first_bid_within_1s=first is not None and first <= 1,
                max_gap_s=gap, decision_s=decision, exit_bid_cents=price_at_exit,
                execution_allowed=False)
