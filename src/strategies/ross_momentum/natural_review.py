"""Offline P01 attribution. Never promote manual or counterfactual SIM rows."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
import json


def _clock(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() is None:
        raise ValueError("naive clock")
    return t.astimezone(timezone.utc)


def _replay(archive, symbol, cid, previous_day):
    """Only the shared handoff can establish selection, reconfirmation and management."""
    from .observation_windows import replay_windows

    # Use this exact open archive, including when it is nested in a bundle.
    output = replay_windows([archive.fp], symbol, cid, previous_day)
    return [
        r
        for r in map(json.loads, output["ross_tests.jsonl"].splitlines())
        if r.get("lane") == "FOCUS_STREAM_SIM" and r.get("execution_allowed") is False
    ]


def review(archive, *, previous_day=None):
    """Attribute original focus triggers. Supply a verified previous session for positive proof."""
    if len(set(archive.namelist())) != len(archive.namelist()):
        raise ValueError("ambiguous archive")
    meta = json.loads(archive.read("metadata.json"))
    epoch = meta["connection_epoch"]
    if meta.get("execution_allowed") is not False or type(epoch) is not int or epoch <= 0:
        raise ValueError("unbound scope")
    start, end = map(_clock, (meta["capture_start_utc"], meta["capture_end_utc"]))
    selections = defaultdict(list)
    with archive.open("ross_tests.jsonl") as stream:
        for row in map(json.loads, stream):
            if (
                row.get("lane") == "E1_SELECTION"
                and row.get("execution_allowed") is False
                and row.get("manual_symbol") is False
                and type(row["con_id"]) is int
            ):
                selections[row["symbol"], row["con_id"]].append((_clock(row["decision_utc"]), row))
    charts, receipts, events = {}, defaultdict(list), []
    with archive.open("focus_bars.jsonl") as stream:
        for index, row in enumerate(map(json.loads, stream)):
            kind = row["kind"]
            if kind not in (
                "CHART_REVIEW",
                "NO_FRESH_BOOK",
                "BOOK_WAIT_SAMPLE",
                "FRESH_BOOK_STUDY",
                "STOP_ALREADY_BREACHED",
                "SESSION_ENDED",
            ):
                continue
            if (
                row.get("execution_allowed") is not False
                or row["connection_epoch"] != epoch
                or any(type(row[k]) is not int or row[k] <= 0 for k in ("request_id", "con_id"))
            ):
                raise ValueError("unbound chart")
            identity = row["symbol"], row["con_id"], row["request_id"]
            if kind != "CHART_REVIEW":
                receipts[row["event_id"]].append((index, identity, row))
                continue
            if row["risk_off"]:
                continue
            for trigger in row["triggers"]:
                if trigger["bar_close_utc"] != row["bar_close_utc"]:
                    continue
                key = trigger["event_id"]
                if key in charts:
                    raise ValueError("duplicate natural event")
                charts[key] = index, identity, row, trigger

    validated = {}
    for key, (index, identity, chart, trigger) in charts.items():
        symbol, cid, rid = identity
        close, decision, finished = map(
            _clock, (chart["bar_close_utc"], chart["decision_utc"], chart["finished_utc"])
        )
        if not (start <= decision <= finished <= end and close <= decision):
            raise ValueError("invalid chart chronology")
        prior = [(t, r) for t, r in selections[symbol, cid] if start <= t <= decision]
        latest = max((t for t, _ in prior), default=None)
        rows = [r for t, r in prior if t == latest]
        selection = rows[0] if len(rows) == 1 else {}
        item = dict(
            symbol=symbol,
            con_id=cid,
            chart_request=rid,
            decision_utc=decision.isoformat(),
            event_id=key,
            family=trigger["family"],
            bar_close_utc=chart["bar_close_utc"],
            review_delay_s=(finished - close).total_seconds(),
            prior_selection=selection.get("state", "NO_UNIQUE_PRIOR_SELECTION"),
            selection_age_s=(decision - latest).total_seconds() if latest else None,
            selection_reasons=selection.get("reasons", []),
            price_waits=0,
            state="NO_TERMINAL_RECEIPT",
            strict_sim=False,
        )
        terminal = None
        for pos, scope, row in receipts[key]:
            if pos <= index or scope != identity or terminal:
                raise ValueError("conflicting book receipt")
            if row["kind"] == "BOOK_WAIT_SAMPLE":
                item["price_waits"] += 1
                continue
            terminal = row
            item["state"] = row["kind"]
            if row["kind"] == "NO_FRESH_BOOK":
                for field in ("admission_block", "terminal_reason", "book_checks"):
                    if field in row:
                        item[field] = row[field]
        if item["state"] == "FRESH_BOOK_STUDY":
            at = _clock(terminal["frozen_utc"])
            item["state"] = "HANDOFF_UNVERIFIED"
            if not finished <= at <= end or (at - close).total_seconds() >= 10:
                item["state"] = "BOOK_CLOCK_MISMATCH"
            elif previous_day:
                if (symbol, cid) not in validated:
                    validated[symbol, cid] = _replay(archive, symbol, cid, previous_day)
                joined = [
                    r
                    for r in validated[symbol, cid]
                    if r["event_id"] == key
                    and r["connection_epoch"] == epoch
                    and _clock(r["decision_utc"]) == at
                    and (r["symbol"], r["con_id"]) == (symbol, cid)
                ]
                if len(joined) == 1:
                    result = joined[0]
                    item["state"] = result["state"]
                    item["strict_sim"] = (
                        result["state"] == "FLAT"
                        and result.get("shares") == 1
                        and result.get("entry_id") is not None
                        and all(
                            result.get(k) == 0
                            for k in (
                                "missing_observation_seconds",
                                "resubscription_count",
                                "reconnect_count",
                            )
                        )
                        and _clock(result["entry_utc"]) == at < _clock(result["exit_utc"]) <= end
                    )
        events.append(item)
    return dict(
        execution_allowed=False,
        triggers=len(events),
        events=events,
        states=dict(Counter(e["state"] for e in events)),
        prior_selection_states=dict(Counter(e["prior_selection"] for e in events)),
        strict_sim=sum(e["strict_sim"] for e in events),
    )
