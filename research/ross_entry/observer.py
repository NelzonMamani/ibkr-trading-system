"""Read-only recording adapters. Never combine timestamps from different clients."""

import csv
import io
import json
from dataclasses import asdict
from decimal import Decimal

from research.ross_selection.activity import load_half
from research.ross_selection.engine1_rvol import stamp
from research.ross_selection.review import _clean_feed
from research.ross_selection.ross_policy import select

from .context import historical
from .replay import Observation, paired, scan
from .selection import Event, M, Selection
from .support import entry_support


def native_selection(row):
    """Advisory only. Preserve the original scanner decision and ranking."""
    try:
        age = stamp(row["utc"]) - stamp(row["asof"])
        if (
            not 0 <= age <= 2 * M
            or type(row.get("con_id")) is not int
            or row["con_id"] <= 0
            or row.get("pct_change_qualification_usable") is not True
        ):
            return "UNKNOWN"
        daily = row.get("rvol_source") in ("MDC_SHARES", "ROSS73_LOT_BOUND")
        volume = row.get("rvol_cumulative") if daily else None
        if (
            daily
            and not 0 <= stamp(row["utc"]) - stamp(row["rvol_calculated_utc"]) <= 2 * M
        ):
            return "UNKNOWN"
        shares = row.get("float_shares")
        if shares is None and row.get("float_millions") is not None:
            shares = row["float_millions"] * 1_000_000
        facts = dict(
            session=row["phase"],
            halted=row.get("halted"),
            price=row["last_price"],
            gain_pct=row["pct_change_resolved"],
            rvol=row.get("rvol") if daily else None,
            volume=volume,
            float_shares=shares,
            catalyst=row.get("catalyst_present"),
            catalyst_status="UNKNOWN",
            allow_one_soft=True,
        )
        if shares is None:
            facts["float_band"] = "UNKNOWN"
        passed, _ = select(facts)
        return "MATCH" if passed else "REJECT"
    except (TypeError, ValueError, KeyError, AttributeError, ArithmeticError):
        return "UNKNOWN"


def _number(value):
    n = Decimal(str(value))
    if not n.is_finite() or not 0 <= n <= 10**15:
        raise ValueError("invalid market measurement")
    return n


def _book(x, key, epoch, t, stream, requested, live):
    symbol, contract = key
    source = int(x["second"]) * M
    bid, ask = (_number(x[k]) * 100 for k in ("bid", "ask"))
    bs, size = (_number(x[k]) for k in ("bid_size", "ask_size"))
    valid = (
        live
        and (x["epoch"], x["stream"], x["symbol"], x["con_id"])
        == (epoch, stream, symbol, contract)
        and requested <= stamp(x["sent"]) <= source <= stamp(x["received"]) == t
        and t - source <= 2 * M
        and source == _number(x["second"]) * M
        and 0 < bid < ask
        and min(bs, size) > 0
        and all(v == int(v) for v in (bid, ask, bs, size))
        and bool(x["id"])
    )
    return [
        t,
        source,
        stream,
        x["id"],
        int(bid),
        int(ask),
        int(bs),
        int(size),
        valid,
        valid,
    ]


def _complete_tape(stream, meta):
    """Validate every callback before filtering by symbol or callback type."""
    expected = meta.get("quote_events")
    dropped = meta.get("quote_events_dropped")
    if (
        type(expected) is not int
        or expected < 0
        or type(dropped) is not int
        or dropped != 0
    ):
        raise ValueError("missing callback coverage")
    header = (
        b"sequence,received_utc,connection_epoch,stream_id,symbol,con_id,"
        b"requested_utc,field,value,market_data_type,feed_conflict,broker_error"
    )
    if stream.readline().rstrip(b"\r\n") != header:
        raise ValueError("unexpected callback columns")
    count = 0
    for count, raw in enumerate(stream, 1):
        if count > expected or not raw.startswith(str(count).encode("ascii") + b","):
            raise ValueError("callback sequence mismatch")
        yield raw
    if count != expected:
        raise ValueError("incomplete callback tape")


def _channels(archive, meta, wanted, begin, end, *, retain_counter_faults=False):
    """Normalized channels. The recovery-only option retains counter faults.

    Ordinary setup studies keep their existing positive-trade stream. Counter
    continuity studies must opt in so that zero, stale and invalid observations
    cannot disappear between otherwise increasing cumulative snapshots.
    """
    epoch = meta["connection_epoch"]
    channels = {k: ([], [], []) for k in wanted}
    peers = {}
    seen = set()
    with archive.open("focus_bars.jsonl") as f:
        for line in f:
            x = json.loads(line)
            if x.get("kind") != "TRADES_5S" or x["connection_epoch"] != epoch:
                continue
            half = load_half(x)
            if not half or x.get("execution_allowed") is not False:
                continue
            second, t, _, high, low, close, v = half
            if begin <= t < end:
                key = x["symbol"], x["con_id"]
                bars = peers.setdefault(key[1], [])
                bars.append(
                    [
                        second * M,
                        t,
                        v,
                        x["request_id"],
                        close * 100,
                        high * 100,
                        low * 100,
                    ]
                )
                if key in channels:
                    channels[key][1].append(bars[-1])
    with archive.open("quote_events.csv") as f:
        count = 0
        for raw in _complete_tape(f, meta):
            if b",paired_book," not in raw and b",rt_volume," not in raw:
                continue
            _, at, ep, sid, s, c, req, field, body, kind, conflict, error = next(
                csv.reader([raw.decode()])
            )
            if (
                field not in ("paired_book", "rt_volume")
                or int(ep) != epoch
                or (s, int(c)) not in wanted
            ):
                continue
            key = s, int(c)
            t = stamp(at)
            if not begin <= t < end:
                continue
            count += 1
            if count > 300000:
                raise ValueError("window too large")
            q, _, tr = channels[key]
            stream = int(sid)
            requested = stamp(req)
            live = _clean_feed(kind, conflict, error) and requested <= t
            x = json.loads(body)
            if field == "paired_book":
                q.append(_book(x, key, epoch, t, stream, requested, live))
            elif live and x.get("fresh") is True:
                mt = int(x["market_ms"]) * 1000
                p, n, total = (
                    _number(x[k]) for k in ("price", "size_raw", "volume_raw")
                )
                identity = (key, mt, p, n, total)
                valid = 0 <= t - mt <= 2 * M and 0 < p < 1000 and total > 0
                if not valid and retain_counter_faults:
                    tr.append([t, mt, stream, float(p * 100), float(n), float(total), False, False])
                    continue
                # The ordinary setup tape deduplicates repeated trades.
                # Recovery continuity must see replays and source regressions.
                if not valid or (identity in seen and not retain_counter_faults):
                    continue
                seen.add(identity)
                tr.append(
                    [
                        t,
                        mt,
                        stream,
                        float(p * 100),
                        float(n),
                        float(total),
                        x.get("single") is True,
                        True,
                    ]
                )
            elif field == "rt_volume" and retain_counter_faults:
                tr.append([t, 0, stream, 0.0, 0.0, 0.0, False, False])
    return channels, peers


def review(archive, meta, selection):
    """Called on validated, completed client 71 archives only."""
    if (
        meta["client_id"] != 71
        or meta["execution_allowed"] is not False
        or meta["phase"] not in ("PRE", "RTH", "AH")
    ):
        raise ValueError("invalid source")
    begin, end = map(stamp, (meta["capture_start_utc"], meta["capture_end_utc"]))
    epoch = meta["connection_epoch"]
    segment = str(begin)
    events = []
    wanted = set()
    for row in csv.DictReader(io.StringIO(selection)):
        if not row["frozen_utc"]:
            continue
        event = Event(
            segment,
            row["symbol"],
            int(row["con_id"]),
            stamp(row["frozen_utc"]),
            row["pillar_match"] == "True"
            and row["risk_hold"] == "False"
            and row["execution_allowed"] == "False",
            row["scanner_fresh"] == "True",
            row["quote_valid"] == "True",
        )
        if begin <= event.at < end:
            events.append(event)
            if event.selected and event.scanner and event.quote:
                wanted.add((event.symbol, event.contract))
    index = Selection(events)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "symbol",
            "con_id",
            *Observation.__annotations__,
            "paired",
            "entry_status",
            "receipt",
            "execution_allowed",
        ]
    )
    counts = dict(
        source_client=71,
        execution_allowed=False,
        contracts=len(wanted),
        books=0,
        valid_books=0,
        observations=0,
        paired=0,
        supported_pairs=0,
    )
    if wanted:
        channels, peers = _channels(archive, meta, wanted, begin, end)
        for (s, c), (q, bars, tr) in sorted(channels.items()):
            counts["books"] += len(q)
            counts["valid_books"] += sum(x[8] for x in q)
            args = meta["phase"], begin, end, q, bars, tr
            signals = list(scan(index, segment, s, c, *args))
            signals.extend(historical(index, segment, s, c, epoch, *args, peers, False))
            signals.sort(key=lambda x: x.at)
            candidates = {id(x) for x in paired(signals)}
            for obs in signals:
                status, receipt = entry_support(obs, q)
                pair = id(obs) in candidates
                counts["observations"] += 1
                counts["paired"] += pair
                counts["supported_pairs"] += pair and status == "SUPPORTED"
                writer.writerow(
                    [s, c, *asdict(obs).values(), pair, status, receipt, False]
                )
                if output.tell() > 8 * 1024 * 1024:
                    raise ValueError("report too large")
    return output.getvalue(), counts
