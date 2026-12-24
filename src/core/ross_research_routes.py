"""PAPER-only focus additions. Never create a signal, authorize an order or alter a candidate."""
from collections import Counter
import re


def ranked_focus(mode, release, journal, ranked, observations, existing, automatic, *, fresh):
    rows = []
    audit = dict(mode=mode, ranks={}, accepted=[], excluded={})
    if mode not in ("COMPARE", "FALLBACK"):
        return rows, audit
    if (not fresh or release is None or journal is None or journal.failed or journal.closed
            or release.journal is not journal or not release.scope or release.attempted
            or release.rejection or release.focus_streams is None or release.focus_streams.disabled):
        return rows, dict(audit, state="UNAVAILABLE")
    if mode == "FALLBACK" and automatic:
        return rows, dict(audit, state="ROSS_ACTIVE")
    names = Counter(getattr(x,"symbol",None) for x in observations)
    ids = Counter(getattr(x,"con_id",None) for x in observations)
    prior = {x.symbol:x for x in existing}
    for rank, symbol in enumerate(ranked[:5], 1):
        if type(symbol) is not str or not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,14}",symbol):
            continue
        reason = None
        audit["ranks"].setdefault(symbol,rank)
        if symbol in ("SPY","QQQ"):
            reason = "BENCHMARK"
        elif ranked.count(symbol)!=1 or names[symbol]!=1:
            reason = "UNRESOLVED_SYMBOL"
        else:
            row = next(x for x in observations if x.symbol==symbol)
            cid = getattr(row,"con_id",None)
            if (type(cid) is not int or not 0<cid<2**31 or ids[cid]!=1
                    or any(x.symbol!=symbol and getattr(x,"con_id",None)==cid for x in existing)
                    or (symbol in prior and getattr(prior[symbol],"con_id",None)!=cid)):
                reason = "UNRESOLVED_CONTRACT"
            elif (getattr(row,"halted",None) or getattr(row,"prep_only",None)
                  or getattr(row,"live_confirmation_pending",None)
                  or getattr(row,"execution_eligible",None) is False
                  or getattr(row,"data_quality_ok",None) is False):
                reason = "INELIGIBLE"
            else:
                audit["accepted"].append(symbol)
                if symbol not in prior:
                    rows.append(row)
        if reason:
            audit["excluded"][symbol] = reason
    return rows, dict(audit,state="EVALUATED")


def source(selection, symbol):
    if not selection:
        return "OTHER"
    labels = []
    if symbol in selection.get("automatic",()):
        labels.append("ROSS")
    if symbol in selection.get("top5",{}).get("accepted",()):
        labels.append("TOP5")
    if symbol in selection.get("manual",()):
        labels.append("MANUAL")
    if len(labels)>1:
        return "+".join(labels)
    return "AUTOMATIC" if labels==["ROSS"] else labels[0] if labels else "OTHER"


def pattern_evidence(traces, cycle_time, symbols):
    """Only trace records produced on this invocation. Detection does not imply a signal."""
    found = {}
    for trace in traces:
        symbol = getattr(trace, "symbol", None)
        if symbol not in symbols or getattr(trace,"cycle_id",None)!=cycle_time:
            continue
        for pattern in getattr(trace,"detected_pattern_ids",()) or ():
            if isinstance(pattern,str) and pattern.strip():
                found.setdefault(symbol,set()).add(pattern)
    return {k:sorted(v) for k,v in found.items()}
