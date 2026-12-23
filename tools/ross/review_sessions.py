"""Offline P01 review. Rebuild from original ZIPs or their 4h bundles."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile
from src.strategies.ross_momentum import focus_activity, natural_review, volume_review
from src.strategies.ross_momentum.focus_bidask import instant
from src.strategies.ross_momentum.observation_management import review_intrabar
from src.strategies.ross_momentum import setup_progress
from tools.ross.policy_statistics import policy_statistics
from tools.ross.worker_review import workers, at_decision
from src.strategies.ross_momentum.native_delta import breakdown as native_breakdown
from src.strategies.ross_momentum.native_delta import triangulate


def float_context(receipts, event, decision):
    """Describe only the latest provider receipts already visible at the decision."""
    from src.strategies.ross_momentum.observation_float import _bounds, provider_pair_state
    from itertools import combinations

    symbol, cid = event["symbol"], event["con_id"]
    latest = {}
    for row in receipts:
        if not isinstance(row, dict) or (row.get("symbol"), row.get("con_id")) != (symbol, cid):
            continue
        try:
            received = instant(row["received_utc"])
            available = instant(row.get("available_utc", row["received_utc"]))
            if not instant(row["requested_utc"]) <= received <= available <= decision:
                continue
            name = row["provider"]
            if not isinstance(name, str):
                continue
            old = latest.get(name)
            if old and received < old[0]:
                continue
            valid = row if _bounds(row, symbol, cid) else None
            if old and received == old[0] and (not old[1] or not valid or any(
                old[1][k] != valid[k] for k in ("shares", "display", "page_sha256")
            )):
                valid = None
            latest[name] = received, valid
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
    usable = [row for _, row in latest.values() if row]
    states = {provider_pair_state(a, b, symbol, cid) for a, b in combinations(usable, 2)}
    state = next((s for s in ("CONFLICT", "PRECISION_UNCERTAIN", "UNAVAILABLE",
                              "AGREE_REVIEW_ONLY") if s in states),
                 "SINGLE_PROVIDER" if usable else "NO_VALID_RECEIPT")
    return dict(state=state, execution_allowed=False, providers={
        name: dict(shares=row["shares"], age_s=(decision - received).total_seconds(),
                   cached=row.get("cached") is True)
        for name, (received, row) in latest.items() if row
    })


def news_context(history, at, epoch, identity=None):
    """Report archived broker coverage separately from external RSS and qualification."""
    from src.strategies.ross_momentum.observer_news_bridge import broker_triage
    from src.strategies.ross_momentum.observation_selection import _issuer_articles, _time
    from datetime import datetime, timezone

    connected = datetime.fromtimestamp(epoch // 10**9, timezone.utc).replace(
        microsecond=epoch % 10**9 // 10**6 * 1000)
    groups = defaultdict(lambda: defaultdict(list))
    for r in history:
        if not isinstance(r, dict) or r.get("kind") not in ("issuer", "news"):
            continue
        key = r.get("symbol"), r.get("con_id")
        if (not isinstance(key[0], str) or type(key[1]) is not int
                or (identity is not None and key != identity)
                or r.get("connection_epoch", epoch) != epoch
                or r.get("state") not in ("COMPLETE", "EMPTY")):
            continue
        start, end = _time(r.get("requested_utc")), _time(r.get("ended_utc"))
        items = r.get("items")
        if (start and end and connected <= start <= end <= at and isinstance(items, list)
                and all(isinstance(i, dict) and (t := _time(i.get("received_utc")))
                        and start <= t <= end for i in items)):
            groups[key][r["kind"]].append(dict(r, connection_epoch=epoch))
    output = []
    for key, lanes in sorted(groups.items()):
        articles = [i for r in lanes["news"] if r["state"] == "COMPLETE" for i in r["items"]]
        links = broker_triage(articles, at)
        matched = set()
        if len(lanes["issuer"]) == len(lanes["news"]) == 1:
            issuer, news = lanes["issuer"][0], lanes["news"][0]
            if len(issuer["items"]) == 1:
                refs = {r["kind"]: r.get("request_id") for r in (issuer, news)}
                matched.update(_issuer_articles([issuer, news], refs, key, at, epoch, connected,
                                                issuer["items"][0].get("name"), require_fresh=True))
        output.append(dict(symbol=key[0], con_id=key[1], records=len(articles),
                           distinct_ids=links["distinct_ids"], fresh_ids=len(links["eligible_ids"]),
                           issuer_matches=len(matched.intersection(links["eligible_ids"])),
                           issuer_routes=sorted({links["triage_by_id"][k]["route"]
                                                 for k in matched.intersection(links["eligible_ids"])}),
                           qualified=False, execution_allowed=False))
    return output


def sources(paths):
    for path in paths:
        with ZipFile(path) as z:
            if "metadata.json" in z.namelist():
                yield Path(path).read_bytes()
            elif "coverage.json" in z.namelist():
                for item in json.loads(z.read("coverage.json"))["files"]:
                    data = z.read(item["name"])
                    if sha256(data).hexdigest() != item["sha256"]:
                        raise ValueError("bundle checksum")
                    yield data
            else:
                raise ValueError("unrecognised capture")


def activity_at(windows, item, at):
    """Use only closed windows available on the triggering chart subscription."""
    return max((a for a in windows
                if (a["symbol"], a["con_id"], a["request_id"]) ==
                (item["symbol"], item["con_id"], item["chart_request"])
                and instant(a["available"]) <= at and 0 <= at.timestamp() - a["end"] < 10),
               key=lambda a: a["end"], default=None)


def _require_paired_receipts(result, archive, meta):
    liquidity = result["liquidity"]
    count = liquidity["metrics"].get("unverified_pairs", 0)
    status = liquidity["validation"]
    if not count and status not in ("COUNTER_MISMATCH", "INCOMPLETE_JOURNAL"):
        return
    # Diagnose boundary references, never synthesize or accept the missing raw events.
    from csv import DictReader
    from io import TextIOWrapper
    start = instant(meta["capture_start_utc"])
    prior_rows = 0
    if count:
        with TextIOWrapper(archive.open("seconds.csv")) as stream:
            for sample in DictReader(stream):
                if sample.get("book_source") == "TICK_BID_ASK" and sample.get("bid_received_utc"):
                    prior_rows += int(instant(sample["bid_received_utc"]) < start)
    raise ValueError(f"unverified paired quote in decision archive at {start.isoformat()} "
                     f"validation={status} unverified={count} references_before_start={prior_rows}")


def segment(z, meta, previous, *, observe=None, previous_pairs=None):
    if meta.get("execution_allowed") is not False or len(set(z.namelist())) != len(
        z.namelist()
    ):
        raise ValueError("unsafe capture")
    import csv
    from io import TextIOWrapper

    samples = [
        int(instant(r["time_utc"]).timestamp())
        for r in csv.DictReader(TextIOWrapper(z.open("heartbeat.csv")))
    ]
    if len(set(samples)) != len(samples) or len(samples) != meta["recorded_seconds"]:
        raise ValueError("invalid heartbeat coverage")
    result = dict(
        sample_seconds=samples,
        connection_epoch=meta.get("connection_epoch"),
        day=meta["ny_date"],
        phase=meta["phase"],
        start=meta["capture_start_utc"],
        end=meta["capture_end_utc"],
        build=meta.get("collector_build", meta["collector_version"]),
        seconds=meta["recorded_seconds"],
        liquidity=focus_activity.liquidity(z, meta, previous_pairs=previous_pairs),
    )
    if meta.get("collector_build") in ("7.4-pulse", "7.5-pulse", "7.6-pulse"):
        from tools.ross.print_review import audit, promotion_review

        result["print_quality"] = audit(z, meta)
        if result["print_quality"]["complete"]:
            result["promotions"] = promotion_review(z, meta)
        if (
            meta["collector_build"] in ("7.5-pulse", "7.6-pulse")
            and result["print_quality"]["complete"]
        ):
            from tools.ross.print_review import volume_links

            result["volume_links"] = volume_links(z, meta)
    if (
        meta["phase"] in ("PRE", "RTH", "AH")
        and meta.get("research_mode") == "ROSS_READ_ONLY"
        and meta.get("evidence_class") in (None, "NATURAL_READ_ONLY")
        and meta.get("mode") in (None, "READ_ONLY")
    ):
        result.update(evidence_class="NATURAL_READ_ONLY", mode="READ_ONLY")
        result.update(
            activity=list(focus_activity.activity_series(z, meta["connection_epoch"])),
            volume=volume_review.review(z),
            natural=natural_review.review(z, previous_day=previous),
            exits=review_intrabar(z, observe=observe),
            setup_followup=setup_progress.review(z),
            historical_comparison=setup_progress.historical_comparison(z, meta),
        )
        from src.strategies.ross_momentum.native_delta import (
            samples as native_samples,
            compare as compare_native,
        )

        result["native_volume_delta"] = compare_native(
            native_samples(z, meta), result["activity"]
        )
        _require_paired_receipts(result, z, meta)
        from tools.ross.trigger_diagnostics import diagnose

        diagnose(z, meta, result["natural"]["events"], previous)
        history = json.loads(z.read("history.json"))
        result["worker_review"] = workers(meta)
        for comparison in result["exits"].get("comparisons", []):
            comparison["workers_at_sim_entry"] = at_decision(
                result["worker_review"], comparison, instant(comparison["entry_utc"]))
        result["broker_news_at_end"] = news_context(history, instant(result["end"]), result["connection_epoch"])
        for item in result["natural"]["events"]:
            decision = instant(item["decision_utc"])
            item["workers_at_decision"] = at_decision(result["worker_review"], item, decision)
            item["broker_news_at_decision"] = news_context(
                history, decision, result["connection_epoch"], (item["symbol"], item["con_id"]))
            item["float_context"] = float_context(meta.get("float_receipts") or [], item, decision)
            if "timed_handoff" in item:
                handoff_at = instant(item["timed_handoff"]["frozen_utc"])
                item["workers_at_handoff"] = at_decision(result["worker_review"], item, handoff_at)
                item["broker_news_at_handoff"] = news_context(
                    history, handoff_at, result["connection_epoch"], (item["symbol"], item["con_id"]))
                item["volume_at_handoff"] = volume_review.evidence_at(
                    result["volume"]["points"], item, handoff_at
                )
            item["activity"] = activity_at(result["activity"], item, decision)
            if "timed_handoff" in item:
                item["activity_at_handoff"] = activity_at(result["activity"], item, handoff_at)
                item["float_at_handoff"] = float_context(meta.get("float_receipts") or [], item, handoff_at)
            points = result["volume"]["points"]
            item["volume"] = volume_review.evidence_at(points, item, decision)
            price_time = item["diagnostic"].get("price_ready_utc")
            if price_time:
                item["volume_at_price"] = volume_review.evidence_at(
                    points, item, instant(price_time)
                )
    return result


def _worker_counts(counts, prefix, evidence):
    """Count observation coverage only. Never imply a PAPER permission or broker receipt."""
    counts[prefix + "_observations"] += 1
    news = evidence.get("news")
    if news is None:
        counts[prefix + "_news_unknown"] += 1
    else:
        counts[prefix + "_news_" + news["review"].lower()] += 1
        counts[prefix + "_news_incomplete"] += int(news["incomplete"])
    shares = evidence.get("float", {})
    if not shares.get("fresh_at_collection"):
        counts[prefix + "_float_missing"] += 1
    else:
        counts[prefix + "_float_single"] += int(len(shares["fresh_at_collection"]) == 1)
        counts[prefix + "_float_cache_dispute"] += int(any(
            item["refresh_review"] for item in shares.get("cache_comparison", {}).values()))


def aggregate(segments):
    groups = defaultdict(Counter)
    for r in segments:
        c = groups[r.get("day", "ALL"), r["phase"], r["build"]]
        c.update(r["liquidity"]["clock"])
        c.update(r["liquidity"]["metrics"])
        c.update(
            {
                "attention_" + k: v
                for k, v in r["liquidity"]
                .get("attention", {})
                .get("snapshots", {})
                .items()
            }
        )
        c.update(
            {
                "followup_" + k: v
                for k, v in r.get("setup_followup", {}).get("counts", {}).items()
            }
        )
        c["segments"] += 1
        c["seconds"] += r["seconds"]
        c["activity_windows"] += len(r.get("activity", []))
        c["rvol_observations"] += sum(
            p["rvol"] is not None for p in r.get("volume", {}).get("points", [])
        )
        for point in r.get("volume", {}).get("points", []):
            if "phase_over_full_day_adv20" in point:
                c["extended_phase_adv20_observations"] += 1
            if point.get("matched_phase_ratio") is not None:
                c["matched_phase_observations"] += 1
            elif r["phase"] in ("PRE", "AH"):
                c["extended_phase_without_matched_history"] += 1
        c["triggers"] += r.get("natural", {}).get("triggers", 0)
        # Per-trigger windows can overlap. Count windows, never infer exchange downtime.
        for event in r.get("natural", {}).get("events", []):
            if event.get("symbol") not in ("SPY", "QQQ"):
                for step in ("decision", "handoff"):
                    if "workers_at_" + step in event:
                        _worker_counts(c, "stock_" + step, event["workers_at_" + step])
            c["pair_" + event.get("pair_diagnosis", "UNASSESSED")] += 1
            if "timing_checks" in event:
                c["timing_reviewed"] += 1
                if "timed_handoff" in event:
                    c["research_handoffs"] += 1
                elif event["timing_checks"].get("NO_VALID_PRINT"):
                    c["blocked_with_missing_print"] += 1
            if "bid_coverage" in event:
                gaps = event["bid_gaps"]
                c["bid_windows"] += 1
                c["bid_windows_with_silence"] += int(bool(gaps))
                c["bid_windows_cut_short_by_stream"] += int(
                    "observation_cutoff" in event
                )
                for reason in {gap["reason"] for gap in gaps}:
                    c["bid_windows_with_" + reason] += 1
        for comparison in r.get("exits", {}).get("comparisons", []):
            if comparison.get("symbol") not in ("SPY", "QQQ") and "workers_at_sim_entry" in comparison:
                _worker_counts(c, "stock_sim_entry", comparison["workers_at_sim_entry"])
            if "protection_review" in comparison:
                c["protective_" + comparison["protection_review"]] += 1
            for binding in comparison.get("sim_rebindings", []):
                c["replacement_watches"] += 1
                c["replacement_with_new_bid"] += int("first_bid_utc" in binding)
            audit = comparison.get("protection_audit")
            if audit:
                kind = "control" if comparison["symbol"] in ("SPY", "QQQ") else "stock"
                prefix = "protection_" + kind + "_"
                c[prefix + audit["comparison"]] += 1
                c[prefix + "continuous"] += int(audit["continuous"])
                c[prefix + "ledger_backed"] += int(audit.get("ledger_backed_continuity") is True)
                c[prefix + "over_2s"] += int(audit["max_bid_silence_s"] > 2)
            signal = comparison.get("protective_signal") or {}
            if (comparison.get("protection_review") == "EXIT_REQUESTED"
                    and signal.get("recovery_state") == "AWAITING_VERIFIED_RECEIPT"
                    and signal.get("fill_inferred") is False):
                c["protective_awaiting_receipt_at_signal"] += 1
                if signal.get("seconds_before_sampled_exit") is None:
                    c["protective_without_sampled_exit"] += 1
        c["strict_sim"] += r.get("natural", {}).get("strict_sim", 0)
        c.update(
            {"sim_" + k: v for k, v in r.get("exits", {}).get("states", {}).items()}
        )
    result = []
    for (day, phase, build), c in sorted(groups.items()):
        result.append(
            dict(
                day=day,
                phase=phase,
                build=build,
                **c,
                ranked_live_rate=c["ranked_live"] / c["ranked_rows"]
                if c["ranked_rows"]
                else None,
                primary_joint_rate=c["primary_joint"] / c["rows"]
                if c["rows"]
                else None,
                joint_gain_points=100 * c["paired_with_trade"] / c["rows"]
                if c["rows"]
                else None,
                joint_rate=c["joint"] / c["rows"] if c["rows"] else None,
                mean_spread_bps=c["spread_bps_sum"] / c["fresh_books"]
                if c["fresh_books"]
                else None,
            )
        )
    return result


def adjacent_adv_context(previous, current):
    """Research only. Reuse completed daily history, never old intraday totals."""
    from decimal import Decimal, localcontext

    if (not previous or current.get("phase") not in ("PRE", "AH")
            or not current.get("connection_epoch")
            or any(previous.get(k) != current.get(k)
                   for k in ("day", "phase", "build", "connection_epoch"))
            or not previous.get("sample_seconds") or not current.get("sample_seconds")
            or max(previous["sample_seconds"]) + 1 != min(current["sample_seconds"])):
        return
    for event in current.get("natural", {}).get("events", []):
        point = event.get("volume")
        if not point or "adv20" in point or "rvol_block" in point:
            continue
        decision = instant(event["decision_utc"])
        bases = {}
        for segment in (previous, current):
            for row in segment["volume"]["points"]:
                if ((row["symbol"], row["con_id"]) != (event["symbol"], event["con_id"])
                        or "adv20" not in row or instant(row["available_utc"]) > decision):
                    continue
                dates = tuple(row["prior_dates"])
                adv = Decimal(row["adv20"])
                if (not adv.is_finite() or adv <= 0 or len(set(dates)) != 20 or len(dates) != 20
                        or max(dates) >= current["day"].replace("-", "")):
                    continue
                key = (adv, dates)
                received = instant(row["available_utc"])
                bases[key] = min(bases.get(key, received), received)
        if len(bases) != 1:
            continue
        (adv, dates), receipt = next(iter(bases.items()))
        if receipt >= instant(current["start"]):
            continue
        with localcontext() as ctx:
            ctx.prec = 45
            event["prior_segment_adv_context"] = dict(
                adv20=str(adv), prior_dates=dates, evidence_utc=receipt.isoformat(),
                available_utc=max(receipt, instant(point["available_utc"])).isoformat(),
                phase_over_full_day_adv20=str(Decimal(point["phase_volume"]) / adv),
                execution_allowed=False,
            )


def ordered_archives(paths):
    """One chronological copy per recording, including files inside bundles."""
    seen = set()
    archives = []
    for data in sources(paths):
        key = sha256(data).hexdigest()
        if key in seen:
            continue
        seen.add(key)
        with ZipFile(BytesIO(data)) as z:
            m = json.loads(z.read("metadata.json"))
            archives.append((instant(m["capture_start_utc"]), key, data))
    return sorted(archives)


def receipt_context(path, archives):
    """Seed only raw paired receipts from one preceding ZIP. Never include its decisions."""
    if path is None:
        return {}
    from tools.ross.print_review import audit

    context = ordered_archives([path])
    if len(context) != 1 or not archives:
        raise ValueError("one preceding segment and a target are required")
    start, digest, raw = context[0]
    with ZipFile(BytesIO(raw)) as z, ZipFile(BytesIO(archives[0][2])) as target:
        old = json.loads(z.read("metadata.json"))
        new = json.loads(target.read("metadata.json"))
        if (start >= archives[0][0] or old.get("end_reason") != "ROTATE"
                or old.get("execution_allowed") is not False or old.get("quote_events_dropped") != 0
                or abs((archives[0][0] - instant(old["capture_end_utc"])).total_seconds()) > .1
                or any(not old.get(k) or old[k] != new.get(k) for k in
                       ("run", "connection_epoch", "ny_date", "phase", "collector_build", "source_sha256"))
                or len(z.namelist()) != len(set(z.namelist()))
                or z.testzip() is not None or not audit(z, old)["complete"]):
            raise ValueError("unrelated or incomplete receipt context")
        previous = {}
        focus_activity.rotate_pairs(focus_activity.paired_index(z, old), old, previous)
        previous["context_sha256"] = digest
        return previous


def review(paths, prior=None, *, receipt_zip=None):
    results = []
    archives = ordered_archives(paths)
    previous_pairs = receipt_context(receipt_zip, archives)
    context_hash = previous_pairs.get("context_sha256")
    for _, key, data in archives:
        with ZipFile(BytesIO(data)) as z:
            m = json.loads(z.read("metadata.json"))
            result = segment(z, m, (prior or {}).get(m["ny_date"]), previous_pairs=previous_pairs)
            adjacent_adv_context(results[-1] if results else None, result)
            results.append(dict(result, sha256=key))
    results.sort(key=lambda x: instant(x["start"]))
    occupied = set()
    for r in results:
        samples = set(r.pop("sample_seconds"))
        if occupied.intersection(samples):
            raise ValueError("overlapping sample seconds")
        occupied.update(samples)
    minutes = volume_review.reconcile_minutes(results)
    phase_comparison = volume_review.compare_phase_history(results)
    return dict(
        execution_allowed=False,
        receipt_context_sha256=context_hash,
        policy_statistics=policy_statistics(results),
        volume_comparison=minutes,
        three_source_volume=triangulate(results, minutes),
        native_delta_by_contract=native_breakdown(results),
        phase_comparison=phase_comparison,
        prior_minute_gaps=volume_review.prior_minute_gaps(results),
        daily=aggregate(results),
        cumulative=aggregate([dict(r, day="ALL") for r in results]),
        segments=results,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("archives", nargs="+", type=Path)
    p.add_argument(
        "--prior-sessions",
        type=Path,
        help="JSON mapping NY date to verified prior trading date YYYYMMDD",
    )
    p.add_argument("--receipt-zip", type=Path, help="Prior rotation for quote receipts only")
    a = p.parse_args()
    print(
        json.dumps(
            review(
                a.archives,
                json.loads(a.prior_sessions.read_text()) if a.prior_sessions else None,
                receipt_zip=a.receipt_zip,
            ),
            allow_nan=False,
        )
    )
