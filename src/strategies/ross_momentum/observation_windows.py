"""Offline V5 replay for one contract across consecutive quarter-hours.

Run as a module with a symbol, conId, prior trading date YYYYMMDD and ZIPs
in chronological order. Writes reports to a new directory, never to the inputs.
"""
import csv
from hashlib import sha256
import re
import io
import json
from datetime import datetime, timedelta, timezone
from math import isfinite
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from src.strategies.ross_momentum.observation_callbacks import callback_quality
from src.strategies.ross_momentum.observation_float import provider_pair_state
from src.strategies.ross_momentum.observation_replay import experiments, stamp
from src.strategies.ross_momentum.observation_reports import trigger_files


_INTERRUPTIONS = {"LOST_SESSION", "DISCONNECTED", "IB_ERROR_502", "IB_ERROR_504",
                  "IB_ERROR_1100", "IB_ERROR_1101", "IB_ERROR_1102", "IB_ERROR_1300"}


def _float_pair(meta, fact, capture, frozen):
    """Reconcile the claimed conservative float against the archived provider pages."""
    values = {}
    try:
        for row in meta["float_receipts"]:
            if (row["symbol"], row["con_id"]) != (fact["symbol"], fact["con_id"]):
                continue
            received = stamp(row["received_utc"])
            if not received <= stamp(row.get("available_utc", row["received_utc"])) <= frozen:
                continue
            name, shares = row["provider"], row.get("shares")
            if (name in values or row.get("issue") or type(row["con_id"]) is not int
                    or type(shares) is not int or not 0 < shares < 10**13
                    or not re.fullmatch("[a-f0-9]{64}", row["page_sha256"])
                    or not capture <= stamp(row["requested_utc"]) <= received):
                return False
            values[name] = row
        if set(values) != {"FINVIZ", "STOCKANALYSIS"}:
            return False
        state = provider_pair_state(values["FINVIZ"], values["STOCKANALYSIS"],
                                    fact["symbol"], fact["con_id"])
        return (state == "AGREE_REVIEW_ONLY" and type(fact.get("float_shares")) is int
                and max(row["shares"] for row in values.values()) == fact["float_shares"])
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        return False


def _volume_bound(meta, fact, tick, capture):
    """Validate both share-unit witnesses before using this archive's calibration."""
    try:
        from src.ibkr.volume_calibration import validate_paper_volume_calibration

        cal = meta["calibrations"][str(tick["con_id"])]
        available = stamp(cal["available_utc"])
        record = cal["record"]
        digest = sha256(json.dumps(record, allow_nan=False, sort_keys=True).encode()).hexdigest()
        if (meta["status"] != "SAMPLED" or not capture <= available <= stamp(tick["frozen_utc"])
                or cal["id"] != digest or fact["calibration_id"] != digest
                or cal["source"] not in ("LOCAL_TWS_OCR", "LOCAL_COMPARISON")
                or type(meta["client_id"]) is not int or meta["client_id"] != 71
                or type(meta["server_version"]) is not int):
            return False
        # A later decision must never make an incomplete calibration appear timely.
        scope = validate_paper_volume_calibration(record, now=available)
        return (scope["symbol"] == cal["symbol"] == tick["symbol"]
                and scope["con_id"] == tick["con_id"]
                and scope["connection_epoch"] == meta["connection_epoch"]
                and scope["client_id"] == meta["client_id"]
                and scope["server_version"] == meta["server_version"]
                and scope["sdk_distribution"] == "10.50.2"
                and scope["primary_exchange"] == cal["primary_exchange"] == tick["primary_exchange"]
                and capture <= stamp(record["probe"]["watchlist"]["received_at_utc"]))
    except (ImportError, KeyError, TypeError, AttributeError, ValueError, RuntimeError, OverflowError):
        return False


def _without_empty_primary_clocks(row):
    """CSV has empty columns even on streams without a secondary primary book."""
    tick = row.copy()
    for field in ("primary_bid", "primary_ask", "primary_bid_size", "primary_ask_size"):
        clock = field + "_received_utc"
        if tick.get(field) == "" and tick.get(clock) == "":
            del tick[clock]
    return tick


def _history_identity(seen, item, epoch, previous_day, at):
    """Only an identical price projection can reuse a prior request across windows."""
    from .observation_selection import _cached_close
    rid = item["request_id"]
    if (type(rid) is not int or rid <= 0 or item.get("connection_epoch", epoch) != epoch):
        raise ValueError("ambiguous history ID")
    key = epoch, rid
    old = seen.get(key)
    if item["kind"] != "previous_close":
        if old is not None:
            raise ValueError("ambiguous history ID")
    else:
        if (_cached_close([item], (item["symbol"], item["con_id"]), rid, previous_day, at, epoch) is None
                or len(item["items"]) != 1 or set(item["items"][0]) != {"date", "ohlc", "received_utc"}):
            raise ValueError("invalid cached close")
        if old is not None:
            expected = old
            if old["kind"] == "daily":
                expected = dict(old, kind="previous_close", source_epoch=epoch,
                                session_date=item["session_date"],
                                items=[{k: bar[k] for k in ("date", "ohlc", "received_utc")}
                                       for bar in old["items"] if bar["date"] == previous_day])
                expected.pop("connection_epoch", None)
            if expected != item:
                raise ValueError("conflicting cached close")
    seen[key] = item


def replay_windows(paths, symbol, con_id, previous_day, *, allow_reconnect=False):
    """Replay one recorded run. Only documented interruptions may change epochs."""
    if not symbol or type(con_id) is not int or con_id <= 0:
        raise ValueError("invalid contract")
    quotes, context, evidence, sources = [], [], [], []
    journal = []
    scope = boundary = None
    ny = ZoneInfo("America/New_York")
    history_ids = {}
    intervals = []
    interrupted = False
    prior_epoch = None
    offset = 0
    for path in paths:
        with ZipFile(path) as archive:
            if len(set(archive.namelist())) != len(archive.namelist()):
                raise ValueError("ambiguous archive")
            meta = json.loads(archive.read("observation.json"))
            start, end = stamp(meta["window_start"]), stamp(meta["window_end"])
            capture = stamp(meta["capture_start_utc"])
            sample_start = capture.replace(microsecond=capture.microsecond//1000*1000)
            identity = tuple(meta[k] for k in ("run", "ny_date", "source_sha256"))
            epoch = meta["connection_epoch"]
            if type(epoch) is not int or epoch <= 0:
                raise ValueError("invalid connection epoch")
            # V5 records time.time_ns() just before connecting to TWS.
            connected = datetime.fromtimestamp(epoch // 10**9, timezone.utc).replace(
                microsecond=epoch % 10**9 // 1000)
            reconnect = prior_epoch is not None and prior_epoch != epoch
            if reconnect:
                if (allow_reconnect is not True or not interrupted or epoch <= prior_epoch
                        or connected < boundary or connected > capture):
                    raise ValueError("unverified reconnect")
            elif prior_epoch is not None and (interrupted or start != boundary):
                raise ValueError("nonconsecutive windows")
            if (not all(identity) or meta["version"] != "5.0" or meta["execution_allowed"] is not False
                    or meta["phase"] not in ("PRE", "RTH", "AH")
                    or start.astimezone(ny).date().isoformat() != meta["ny_date"]
                    or end-start != timedelta(minutes=15) or int(start.timestamp()) % 900
                    or start.microsecond or not start <= capture < end
                    or connected > capture or (scope is not None and identity != scope)):
                raise ValueError("discontinuous or incompatible V5 windows")
            interrupted = meta.get("end_reason") in _INTERRUPTIONS
            if interrupted and meta.get("status") != "PARTIAL":
                raise ValueError("missing interruption evidence")
            if interrupted or meta.get("status") == "PARTIAL":
                end = min(end, stamp(meta["capture_end_utc"]))
            if end <= capture:
                raise ValueError("empty capture interval")
            scope, boundary, prior_epoch = identity, end, epoch
            intervals.append((capture.isoformat(), end.isoformat()))
            sources.append(dict(window_start=start.isoformat(), capture_start=capture.isoformat(),
                                request_offset=offset, run=meta["run"], epoch=epoch,
                                reconnect=reconnect, capture_end=end.isoformat(),
                                end_reason=meta.get("end_reason"), history_ids={}))
            focus = meta.get("stream_study") == "V5_FOCUS_TRADES_5S"
            if focus:
                with archive.open("focus_bars.jsonl") as events:
                    for line in events:
                        event = json.loads(line)
                        if (event["symbol"], event["con_id"]) == (symbol, con_id):
                            if (event["connection_epoch"] != epoch or event["execution_allowed"] is not False
                                    or type(event["con_id"]) is not int):
                                raise ValueError("unbound stream receipt")
                            journal.append(event)
            window_history = set()
            for item in json.loads(archive.read("context.json")):
                if (item["symbol"], item["con_id"]) != (symbol, con_id):
                    continue
                rid = item["request_id"]
                if rid in window_history:
                    raise ValueError("ambiguous history ID")
                _history_identity(history_ids, item, epoch, previous_day, sample_start)
                if item["kind"] != "previous_close" and item["state"] == "COMPLETE" and not (
                        sample_start <= stamp(item["requested_utc"]) <= stamp(item["ended_utc"]) < end):
                    continue
                window_history.add(rid)
                # IBKR history request IDs restart with each connection.
                mapped = len(context) + 1
                sources[-1]["history_ids"][str(rid)] = mapped
                context.append(dict(item, request_id=mapped, connection_epoch=epoch))
            facts = {}
            for line in archive.read("p01_evidence.jsonl").splitlines():
                fact = json.loads(line)
                if (fact["symbol"], fact["con_id"]) != (symbol, con_id):
                    continue
                rid = fact["request_id"]
                if (type(rid) is not int or rid in facts or fact["connection_epoch"] != epoch
                        or fact.get("execution_allowed") is not False):
                    raise ValueError("ambiguous pillar evidence")
                if (fact.get("float_status") == "CORROBORATED"
                        and (focus or "float_receipts" in meta or "float_sources" in fact)
                        and not _float_pair(meta, fact, capture, stamp(fact["frozen_utc"]))):
                    # Preserve chart and protective-stop replay on missing selection evidence.
                    fact.update(float_status="UNVERIFIED", review_ready=False)
                facts[rid] = fact
            count = 0
            last_second = None
            with archive.open("seconds.csv") as raw:
                for count, row in enumerate(csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8")), 1):
                    if (row["symbol"], row["con_id"]) != (symbol, str(con_id)):
                        continue
                    frozen = stamp(row["time_utc"])
                    # seconds.csv truncates the first sample to milliseconds.
                    if (not sample_start <= frozen < end
                            or (last_second is not None and int(frozen.timestamp()) <= last_second)):
                        raise ValueError("out-of-order or misplaced sample")
                    last_second = int(frozen.timestamp())
                    # V5 calls a missing last trade price MISSING even when
                    # a live bid, ask and recent trade timestamp are available.
                    missing_last = row["state"] == "MISSING" and not row.get("last")
                    if ((row["state"] != "LIVE" and not missing_last) or row["market_data_type"] != "1"
                            or row["broker_error"] or row["feed_conflict"] not in ("", "False")
                            or not all(row[k] for k in ("bid", "ask", "last_trade_epoch"))):
                        continue
                    try:
                        last = float(row.get("last"))
                    except (TypeError, ValueError):
                        last = None
                    if last is not None and (not isfinite(last) or last <= 0):
                        last = None
                    try:
                        bid, ask = float(row["bid"]), float(row["ask"])
                    except (ValueError, TypeError):
                        continue
                    if not (isfinite(bid) and isfinite(ask) and 0 < bid <= ask):
                        continue
                    tick = dict(_without_empty_primary_clocks(row), connection_epoch=epoch, connection_start_utc=connected.isoformat(),
                                request_id=offset+count, market_data_type=1, con_id=con_id,
                                rank=int(row["rank"]) if row["rank"] else None,
                                frozen_utc=row["time_utc"], last=last,
                                bid=bid, ask=ask)
                    sample = dict(symbol=symbol, con_id=con_id, request_id=offset+count,
                                  rank=tick["rank"], direct_quote=tick)
                    fact = facts.get(count)
                    if last is not None and fact and fact["frozen_utc"] == row["time_utc"]:
                        if (fact.get("volume_status") == "TWS_CALIBRATED"
                                and (focus or "calibrations" in meta or "calibration_id" in fact)
                                and not _volume_bound(meta, fact, tick, sample_start)):
                            # The price path must remain available for an existing position.
                            fact.update(volume_status="UNVERIFIED", rvol_status="UNVERIFIED",
                                        review_ready=False)
                        if fact.get("review_ready") and (
                                not fact.get("selected_dates") or fact["selected_dates"][0] != previous_day
                                or Decimal(row["raw_volume"]) != fact.get("volume")
                                or fact.get("receipt_ids", {}).get("daily") not in window_history):
                            raise ValueError("unbound volume or prior session")
                        # Continue existing positions through AH without
                        # granting new regular-session entries on early closes.
                        if meta["phase"] == "AH":
                            fact["review_ready"] = False
                        sample["first_complete"] = tick
                        refs = {kind: sources[-1]["history_ids"][str(original)]
                                for kind, original in (fact.get("receipt_ids") or {}).items()
                                if type(original) is int and original in window_history}
                        evidence.append(dict(fact, request_id=offset+count, receipt_ids=refs))
                    quotes.append(sample)
            offset += count
            sources[-1]["rows"] = count
            sources[-1]["callback_quality"] = callback_quality(archive, meta, symbol, con_id)
    if not sources:
        raise ValueError("no windows")
    results = list(experiments(quotes, context, evidence, previous_day, pins=(symbol,),
                               capture_windows=intervals, compare_direct=True))
    if journal:
        from src.strategies.ross_momentum.observation_handoff import stream_outcomes
        results.extend(stream_outcomes(symbol, con_id, journal, quotes, context, evidence, previous_day,
                                       include_probes=True))
    raw = "".join(json.dumps(r, allow_nan=False)+"\n" for r in results)
    return dict(trigger_files(raw), **{"ross_tests.jsonl": raw,
                "windows.json": json.dumps(sources, indent=2)})


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol")
    parser.add_argument("con_id", type=int)
    parser.add_argument("previous_day")
    parser.add_argument("archives", nargs="+")
    parser.add_argument("--allow-reconnect", action="store_true",
                        help="Bridge documented TWS disconnects within one V5 run only")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    reports = replay_windows(args.archives, args.symbol, args.con_id, args.previous_day,
                             allow_reconnect=args.allow_reconnect)
    args.output.mkdir()
    for name, content in reports.items():
        (args.output/name).write_text(content, encoding="utf-8", newline="")
