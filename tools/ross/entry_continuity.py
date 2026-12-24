"""Offline entry timing trials. Keep signal, quote and post-entry clocks separate."""
from datetime import datetime, timedelta
from collections import Counter

from tools.ross.context_decision import entry_clock


def first_candidate(books, ready, deadline, policy):
    """Consider the first bound book meeting the clock rule, without observing any later bid."""
    if policy not in ("BASE", "ONE_SECOND", "POST_SIGNAL"):
        raise ValueError("unknown clock trial")
    identity = None
    for at, bid, ask, q in books:
        if at < ready:
            continue
        if at >= deadline:
            break
        stream = q["stream_id"], q["requested_utc"]
        if identity is None:
            identity = stream
        elif stream != identity:
            return None
        stamps = [datetime.fromisoformat(q[k+"_received_utc"]) for k in ("bid","ask")]
        if q.get("book_source") == "TICK_BID_ASK":
            stamps.append(datetime.fromisoformat(q["book_market_utc"]))
        if max(stamps) > at:
            return None
        if policy == "ONE_SECOND" and at-min(stamps)>timedelta(seconds=1):
            continue
        if policy == "POST_SIGNAL" and min(stamps) <= ready:
            continue
        return at, bid, ask, q
    return None


def shadow(signal, stock, path, ticks, bars):
    from tools.ross.setup_exits import _bound, stamp, study
    ready = stamp(signal["decision"])
    deadline = stamp(signal["bar_close_utc"])+timedelta(seconds=10)
    candidates = [b for b in path if ready <= b[0] < deadline and _bound(stock,b)]
    results = {}
    for policy in ("BASE", "ONE_SECOND", "POST_SIGNAL"):
        candidate = first_candidate(candidates, ready, deadline, policy)
        if candidate is None:
            results[policy] = {"state":"NO_BOOK"}
            continue
        at,bid,ask,q = candidate
        info = dict(delay_s=(at-ready).total_seconds(), ask=ask, bid=bid,
                    risk_cents=ask-signal["stop_cents"], spread_cents=ask-bid)
        if ask < signal["trigger_cents"] or bid <= signal["stop_cents"]:
            results[policy] = dict(info, state="INVALIDATED")
            continue
        book = dict(frozen_utc=at.isoformat(), quote_id=q["stream_id"], bid_cents=bid, ask_cents=ask)
        row = study(dict(signal, book=book), path, "STREAM", ticks, bars)
        opening = row.get("opening")
        if not opening:
            results[policy] = dict(info, state="NO_PROBE", reason=row["state"])
            continue
        clock = entry_clock(at,q,opening["first_bid_s"])
        state = {True:"EXPIRED", False:"HANDOFF", None:"MISSING"}[clock["stale_before_next_bid"]]
        results[policy] = dict(info, state=state, opening=opening["state"], clock=clock,
                               first_bid_s=opening["first_bid_s"])
    return dict(execution_allowed=False, policies=results)


def summarize(rows):
    out = {}
    for policy in ("BASE", "ONE_SECOND", "POST_SIGNAL"):
        pairs = [(r["clock_trials"]["policies"]["BASE"], r["clock_trials"]["policies"][policy])
                 for r in rows]
        matched = [(a,b) for a,b in pairs if all(x["state"] in ("HANDOFF","EXPIRED","MISSING")
                                                 for x in (a,b))]
        out[policy] = dict(states=dict(Counter(b["state"] for a,b in pairs)), matched=len(matched),
                           restored=sum(a["state"]!="HANDOFF" and b["state"]=="HANDOFF" for a,b in matched),
                           lost=sum(a["state"]=="HANDOFF" and b["state"]!="HANDOFF" for a,b in pairs),
                           higher_risk=sum(b["risk_cents"]>a["risk_cents"] for a,b in matched))
    return out
