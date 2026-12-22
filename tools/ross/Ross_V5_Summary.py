"""Summarize finished Ross V5 archives offline. No IBKR dependency."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
import csv
import io
from hashlib import sha256
import json
import re
import sys
import zipfile


def _float_receipts(meta, counters, candidates):
    """Collect one Finviz-miss comparison per contract, keeping V5 evidence immutable."""
    grouped = defaultdict(list)
    for row in meta.get("float_receipts", []):
        if not isinstance(row, dict) or row.get("provider") not in ("FINVIZ", "STOCKANALYSIS"):
            counters["float receipts"]["UNKNOWN_PROVIDER"] += 1
            continue
        name, issue = row["provider"], row.get("issue")
        shares = row.get("shares")
        valid = type(shares) is int and 0 < shares < 10**13
        status = issue if issue in ("HTTPError", "ValueError", "TimeoutError", "URLError") else (
            "SHARES" if valid and not issue else "OTHER_ERROR")
        if row.get("cached"):
            status = "CACHE_HIT" if valid and not issue else "CACHED_FAILURE"
        elif issue in ("IN_FLIGHT", "PROVIDER_BUSY", "PROVIDER_COOLDOWN", "CACHE_UNAVAILABLE"):
            status = issue
        counters["float receipts"][name + "/" + status] += 1
        symbol, cid = row.get("symbol"), row.get("con_id")
        if (isinstance(symbol, str) and re.fullmatch("[A-Z][A-Z0-9]{0,8}", symbol)
                and type(cid) is int and cid > 0):
            grouped[symbol, cid].append(row)
    if candidates is None:
        return
    for (symbol, cid), rows in grouped.items():
        # A symbol with multiple conIds is ambiguous to Yahoo's symbol-only lookup.
        bucket = candidates[symbol][cid]
        pair = {r["provider"]: r for r in rows}
        if len(rows) != 2 or set(pair) != {"FINVIZ", "STOCKANALYSIS"}:
            bucket.add(None)
            continue
        source, failed = pair["STOCKANALYSIS"], pair["FINVIZ"]
        shares = source.get("shares")
        try:
            start, end = (datetime.fromisoformat(meta[k]) for k in ("capture_start_utc", "capture_end_utc"))
            if (start.utcoffset() is None or not all(
                    start <= datetime.fromisoformat(r["requested_utc"])
                    <= datetime.fromisoformat(r["received_utc"]) <= end for r in rows)
                    or failed.get("url") != "https://finviz.com/quote.ashx?t=" + symbol
                    or source.get("url") != f"https://stockanalysis.com/stocks/{symbol.lower()}/statistics/"
                    or not failed.get("issue") or "shares" in failed or source.get("issue")
                    or not re.fullmatch("[0-9a-f]{64}", source["page_sha256"])
                    or type(shares) is not int or not 0 < shares < 10**13):
                bucket.add(None)
                continue
            bucket.add((meta["run"], meta["ny_date"], shares))
        except (KeyError, ValueError, TypeError, OverflowError):
            bucket.add(None)


def _float_review(candidates, provider):
    """An explicitly supplied FloatProvider can compare today's Yahoo value for review only."""
    for symbol, contracts in sorted(candidates.items()):
        if len(contracts) != 1:
            continue
        (cid, readings), = contracts.items()
        if len(readings) != 1 or None in readings:
            continue
        _, _, shares = next(iter(readings))
        prefix = f"{symbol} {cid} STOCKANALYSIS={shares}"
        if provider is None:
            yield prefix + " YAHOO=NOT_REQUESTED"
            continue
        try:
            value, reason = provider.provider_yahoo(symbol)
        except Exception:
            value, reason = None, "REQUEST_ERROR"
        if reason != "OK" or type(value) is not int or not 0 < value < 10**13:
            yield prefix + " YAHOO=UNAVAILABLE"
            continue
        lo, hi = sorted((shares, value))
        same_side = hi <= 20_000_000 or lo > 20_000_000
        state = "AGREE" if same_side and hi * 100 <= lo * 102 else "CONFLICT"
        yield f"{prefix} YAHOO={value} {state}"


def _focus_metrics(z, meta, counters):
    """Keep the live callback study separate from V5 historical trigger counts."""
    if meta.get("stream_study") != "V5_FOCUS_TRADES_5S":
        return
    if "focus_bars.jsonl" not in z.namelist():
        counters["focus coverage"]["MISSING_JOURNAL"] += 1
        return
    with z.open("focus_bars.jsonl") as raw:
        for line in raw:
            try:
                row = json.loads(line)
                kind = row["kind"]
                epoch = row["connection_epoch"]
                if (row.get("execution_allowed") is not False or type(epoch) is not int
                        or epoch <= 0 or epoch != meta["connection_epoch"]
                        or not isinstance(kind, str) or not re.fullmatch("[A-Z0-9_]{1,48}", kind)):
                    raise ValueError("invalid focus receipt")
                metric = None
                if kind == "TRADES_5S":
                    start = row["start"]
                    if not re.fullmatch(r"[0-9]{1,12}", str(start)) or int(start) % 5:
                        raise ValueError("unaligned trade interval")
                    metric = "5s callback"
                    close = datetime.fromtimestamp(int(start) + 5, timezone.utc)
                    end = datetime.fromisoformat(row["received_utc"])
                elif kind in ("CLOSE_10S", "CHART_REVIEW", "STALE_REVIEW"):
                    close = datetime.fromisoformat(row["bar_close_utc"])
                    if kind == "CLOSE_10S":
                        metric = "bar arrival"
                        end = datetime.fromisoformat(row["received_utc"])
                    else:
                        metric = "review completion"
                        end = datetime.fromisoformat(row["finished_utc"])
                        if not close <= datetime.fromisoformat(row["decision_utc"]) <= end:
                            raise ValueError("review chronology")
                elif kind in ("BOOK_WAIT_SAMPLE", "FRESH_BOOK_STUDY"):
                    metric = "waiting for sample" if kind == "BOOK_WAIT_SAMPLE" else "fresh book"
                    close = datetime.fromtimestamp(int(row["event_id"].rsplit(":", 1)[1]), timezone.utc)
                    end = datetime.fromisoformat(row["frozen_utc"])
                if metric:
                    if close.utcoffset() is None or end.utcoffset() is None or end < close:
                        raise ValueError("invalid focus clock")
                    lag = (end-close).total_seconds()
                    bucket = "under 2s" if lag < 2 else "2 to under 10s" if lag < 10 else "10s or more"
                    counters["focus delay from candle close"][metric+" / "+bucket] += 1
                counters["focus journal rows"][kind] += 1
            except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError, OSError):
                counters["focus coverage"]["INVALID_RECEIPT"] += 1


def _clock(raw):
    value = datetime.fromisoformat(raw)
    if value.utcoffset() is None:
        raise ValueError("missing time zone")
    return int(value.timestamp())


def _coverage(z, meta):
    """Use observed seconds. Two partial archives can legitimately share a slot."""
    if "heartbeat.csv" not in z.namelist():
        return None
    start, end = (_clock(meta[k]) for k in ("window_start", "window_end"))
    if end - start != 900 or start % 900:
        raise ValueError("invalid V5 quarter-hour")
    seconds = set()
    with z.open("heartbeat.csv") as stream:
        for row in csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig")):
            tick = _clock(row["time_utc"])
            if not start <= tick < end or tick in seconds:
                raise ValueError("out-of-window or duplicate heartbeat")
            seconds.add(tick)
    if type(meta["recorded_seconds"]) is not int or len(seconds) != meta["recorded_seconds"]:
        raise ValueError("heartbeat count mismatch")
    run = meta["run"]
    if not isinstance(run, str) or not run:
        raise ValueError("missing run")
    return run, start, seconds


def _coverage_lines(coverage):
    def utc(tick):
        return datetime.fromtimestamp(tick, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    for run, slots in sorted(coverage.items()):
        observed = sorted({tick for part in slots for tick in part[1]})
        overlap = sum(len(part[1]) for part in slots) - len(observed)
        starts = {part[0] for part in slots}
        first, last = min(starts), max(starts) + 900
        yield (f"Run {run} | {len(starts)} quarter-hours | {len(observed)} unique heartbeats | "
               f"{overlap} overlapping seconds | {last-first-len(observed)} missing within submitted span")
        cursor = first
        for tick in observed:
            if tick > cursor:
                yield f"  Gap UTC {utc(cursor)} to {utc(tick)}"
            cursor = tick+1
        if cursor < last:
            yield f"  Gap UTC {utc(cursor)} to {utc(last)}"
        if observed:
            yield f"  Observed bounds UTC {utc(observed[0])} to {utc(observed[-1]+1)} (end excluded)"


def _volume_clock(row):
    """Classify LIVE samples by receipt time only. Never infer units from clocks."""
    if row.get("state") != "LIVE":
        return None, None
    if not row.get("raw_volume"):
        return "NO_VOLUME", None
    if row.get("market_data_type") != "1" or row.get("broker_error") or row.get("feed_conflict"):
        return "FEED_UNUSABLE", None
    try:
        if not re.fullmatch(r"[0-9]{1,20}(?:[.]0+)?", row["raw_volume"]) or not int(row["raw_volume"].split(".")[0]):
            return "NOT_POSITIVE_WHOLE", None
        trade = datetime.fromtimestamp(int(row["last_trade_epoch"]), timezone.utc)
        request, received, last, frozen = (datetime.fromisoformat(row[key]) for key in
            ("requested_utc", "raw_volume_received_utc", "last_trade_epoch_received_utc", "time_utc"))
        if not (request <= received <= frozen and trade <= last <= frozen):
            return "CLOCK_ORDER", None
        if not 0 <= (frozen - trade).total_seconds() <= 2:
            return "TRADE_TOO_OLD", None
        if received < trade:
            return "VOLUME_BEFORE_TRADE", None
        return "TIMING_ELIGIBLE", frozen
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return "INVALID_CLOCK", None


def _daily_alignment(record, clocks):
    """One outcome per completed 35-day request in the same archive and contract."""
    try:
        end = datetime.fromisoformat(record["ended_utc"])
        if end.utcoffset() is None or datetime.fromisoformat(record["requested_utc"]) > end:
            return "INVALID_HISTORY_CLOCK"
        samples = clocks.get((record["symbol"], str(record["con_id"])), ())
        if not samples:
            return "NO_TIMING_ELIGIBLE_SAMPLE"
        before = max((t for t in samples if t <= end), default=None)
        if before is None:
            return "ONLY_AFTER_COMPLETION"
        age = (end - before).total_seconds()
        return "PRECEDING_WITHIN_2S" if age <= 2 else "PRECEDING_2_TO_30S" if age <= 30 else "PRECEDING_OVER_30S"
    except (KeyError, ValueError, TypeError, OverflowError):
        return "INVALID_HISTORY_CLOCK"


def summarize(path, *, candidates=None, coverage=None):
    with zipfile.ZipFile(path) as z:
        if len(set(z.namelist())) != len(z.namelist()):
            raise ValueError("duplicate archive member")
        meta = json.loads(z.read("observation.json"))
        if meta.get("version") != "5.0" or meta.get("execution_allowed") is not False:
            raise ValueError("not a V5 read-only interval")
        receipt = _coverage(z, meta) if coverage is not None else None
        stats = Counter()
        contracts = set()
        counters = defaultdict(Counter)
        clocks = defaultdict(list)
        with z.open("seconds.csv") as raw:
            for row in csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig")):
                reason, frozen = _volume_clock(row)
                if reason:
                    counters["LIVE volume timing (all symbols)"][reason] += 1
                if frozen and row.get("symbol") and row.get("con_id"):
                    clocks[row["symbol"], row["con_id"]].append(frozen)
                if row.get("symbol") in ("SPY", "QQQ"):
                    counters["benchmark samples"][row["symbol"]+"/"+row["state"]] += 1
                if not row.get("rank"):
                    continue
                contracts.add(row["con_id"])
                stats[row["state"]] += 1
                if row.get("quote_updates") and int(row["quote_updates"]) > 0:
                    counters["ranked callback rows"]["any"] += 1
                if row.get("last_updates") and int(row["last_updates"]) > 0:
                    counters["ranked callback rows"]["last"] += 1
        for record in json.loads(z.read("context.json")):
            if (record["kind"] == "daily" and record.get("state") == "COMPLETE"
                    and record.get("duration") == "35 D"):
                counters["daily volume timing (not calibration)"][_daily_alignment(record, clocks)] += 1
            if record["kind"] in ("daily", "minute", "ten_second", "news"):
                counters["history"][record["kind"]+"/"+record["state"]] += 1
        replay_issues = set(meta.get("replay_issues") or [])
        if "ross_tests.jsonl" in z.namelist():
            with z.open("ross_tests.jsonl") as raw:
                for line in raw:
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    lane, state = row["lane"], row["state"]
                    counters["replay"][lane+"/"+state] += 1
                    if lane == "E1_SELECTION":
                        counters["selection reasons"].update(row.get("reasons", []))
                    if lane == "E2_COVERAGE":
                        if state == "INCOMPLETE":
                            replay_issues.add(row.get("issue") or "unknown")
                        counters["chart checks"]["evaluated closes"] += row.get("evaluated_closes", 0)
                        counters["chart checks"]["failed attempts"] += row.get("failed_attempts", 0)
                    if lane in ("E2_SYMBOL", "E2_HISTORICAL_ONLY"):
                        for pattern in row.get("patterns", []):
                            if pattern.get("detected"):
                                counters["detections including repeats"][pattern["id"]] += 1
        summary = meta.get("trigger_summary", {})
        triggers = summary.get("trigger_count")
        # V5 can finish writing the report after a replay worker times out.
        analysis = meta.get("analysis")
        if meta.get("collector_version") == "7.0" and (
                meta.get("phase") in ("CLOSED", "ON_PROBE") or meta.get("research_mode") == "RAW_ONLY"):
            analysis = "RAW_ONLY"
        if replay_issues:
            counters["replay issues by interval"].update(sorted(replay_issues))
            if analysis == "COMPLETED":
                analysis = "INCOMPLETE_REPLAY"
        if analysis != "COMPLETED" or type(triggers) is not int:
            triggers = None
        counters["ranked states"].update(stats)
        counters["IB codes"].update(map(str, meta.get("ib_error_codes", [])))
        if meta.get("collector_version") in ("6.0", "7.0"):
            producer = "MDC V" + meta["collector_version"][0]
            imports = meta.get("research_imports") or {}
            for name in ("yfinance", "requests", "feedparser"):
                state = imports.get(name, "NOT_RECORDED")
                counters[producer + " research imports by interval"][name + " / " + str(state)] += 1
            if meta.get("phase") not in ("CLOSED", "ON_PROBE") and meta.get("research_mode") != "RAW_ONLY":
                for lane in ("float", "news"):
                    jobs = [j for j in meta.get("external_evidence", [])
                            if j.get("lane") == lane and j.get("offline") is False]
                    if not jobs:
                        counters[producer + " research coverage"][lane + " / NO_ONLINE_ATTEMPT"] += 1
                    elif not any(j.get("state") == "RETURNED" for j in jobs):
                        counters[producer + " research coverage"][lane + " / NO_RETURN"] += 1
        for job in meta.get("external_evidence", []):
            if (not isinstance(job, dict) or job.get("execution_allowed") is not False
                    or job.get("connection_epoch") != meta.get("connection_epoch")
                    or job.get("lane") not in ("news", "float")):
                raise ValueError("invalid research job")
            label = job["lane"] + (" offline" if job.get("offline") else " research")
            counters[label + " jobs"][str(job.get("state"))] += 1
            for index, result in enumerate(job.get("rows", [])):
                if not isinstance(result, dict) or result.get("execution_allowed") is not False:
                    raise ValueError("invalid research evidence")
                counters[label + " observations"][str(result.get("state"))] += 1
                for obs in result.get("observations", []):
                    counters[label + " providers"][str(obs["provider"]) + " / " + str(obs["status"])] += 1
                # Batch diagnostics are repeated on every symbol.
                if index == 0 and job["lane"] == "news":
                    failures = result.get("batch", {}).get("source_failures", {})
                    counters[label + " source failures"].update(map(str, failures.values()))
        for result in meta.get("volume_coverage", {}).values():
            if result.get("execution_allowed") is not False:
                raise ValueError("invalid volume coverage")
            counters["contract volume coverage"][result["state"]] += 1
        if "volume_rechecks" in meta:
            counters["daily comparison retries"]["queued"] += len(meta["volume_rechecks"])
        if "calibrations" in meta:
            counters["calibration intervals"]["record present" if meta["calibrations"]
                                               else "no record"] += 1
            counters["display intervals"][str(meta.get("display_state", "NO_DISPLAY_METADATA"))] += 1
        if "p01_evidence.jsonl" in z.namelist():
            with z.open("p01_evidence.jsonl") as raw:
                for line in raw:
                    if line.strip():
                        item = json.loads(line)
                        for key in ("volume_status", "rvol_status"):
                            counters[key + " observations"][str(item.get(key, "UNKNOWN"))] += 1
        _focus_metrics(z, meta, counters)
        _float_receipts(meta, counters, candidates)
        if receipt is not None:
            run, start, seconds = receipt
            coverage[run].append((start, seconds))
        return (meta["window_start"], meta.get("recorded_seconds"), len(contracts),
                analysis, triggers, counters)


def report(paths, *, float_provider=None):
    candidates = defaultdict(lambda: defaultdict(set))
    totals = defaultdict(Counter)
    lines = ["Ross V5 / MDC V6 data quality report (including V7) | times in UTC | only completed ZIP files",
             "Window start | seconds | unique ranked contracts | replay | triggers | ranked LIVE / all rows"]
    coverage, seen = defaultdict(list), set()
    loaded = reported = triggers = 0
    for path in sorted(paths):
        try:
            digest = sha256()
            with path.open("rb") as archive:
                for chunk in iter(lambda: archive.read(1024*1024), b""):
                    digest.update(chunk)
            if digest.digest() in seen:
                lines.append(f"{path.name[:18]} | skipped identical ZIP")
                continue
            start, seconds, names, state, count, stats = summarize(path, candidates=candidates, coverage=coverage)
            seen.add(digest.digest())
        except (OSError, ValueError, RuntimeError, EOFError, KeyError, TypeError,
                AttributeError, csv.Error, zipfile.BadZipFile) as exc:
            lines.append(f"{path.name[:18]} | skipped {type(exc).__name__}")
            continue
        loaded += 1
        if count is not None:
            reported += 1
            triggers += count
        ranked = stats["ranked states"]
        lines.append(f"{start} | {seconds} | {names} | {state} | {count if count is not None else 'unknown'} | "
                     f"{ranked['LIVE']} / {sum(ranked.values())}")
        for key, values in stats.items():
            totals[key].update(values)
    lines.append(f"Archives read {loaded}. Trigger counts available for {reported}. Sum of reported triggers {triggers}.")
    lines.extend(_coverage_lines(coverage))
    if loaded > sum(map(len, coverage.values())):
        lines.append("Some archives lack a heartbeat journal. Their time coverage is unverified.")
    lines.append("Counts are per archive. Overlapping runs may repeat observations. LIVE uses V5 trade age.")
    for group, values in sorted(totals.items()):
        if values:
            lines.extend(["", group.upper()])
            lines.extend(f"  {key} = {count}" for key, count in values.most_common(35))
    review = list(_float_review(candidates, float_provider))
    if review:
        lines.extend(["", "FLOAT FALLBACK REVIEW ONLY",
                      "Yahoo comparisons are current lookups and cannot qualify earlier decisions.",
                      *review])
    return "\n".join(lines)+"\n"


if __name__ == "__main__":
    root = Path.home() / "RossObservationEvidence" / "P01_Samples" / "V5"
    day = sys.argv[1] if len(sys.argv) > 1 else datetime.now().strftime("%Y%m%d")
    if datetime.strptime(day, "%Y%m%d").strftime("%Y%m%d") != day:
        raise SystemExit("Expected YYYYMMDD.")
    files = list((root/day).glob("*.zip"))
    if not files:
        raise SystemExit("No finished ZIPs found for "+day)
    text = report(files)
    output = root / ("Ross_Summary_"+day+datetime.now().strftime("_%H%M%S_%f.txt"))
    with output.open("x", encoding="utf-8") as stream:
        stream.write(text)
    print(text)
    print("Summary saved to", output)
