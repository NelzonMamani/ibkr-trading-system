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
from src.strategies.ross_momentum.native_delta import breakdown as native_breakdown
from src.strategies.ross_momentum.native_delta import triangulate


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


def segment(z, meta, previous, *, observe=None):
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
        liquidity=focus_activity.liquidity(z, meta),
    )
    if meta.get("collector_build") in ("7.4-pulse", "7.5-pulse"):
        from tools.ross.print_review import audit

        result["print_quality"] = audit(z, meta)
        if (
            meta["collector_build"] == "7.5-pulse"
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
        )
        from src.strategies.ross_momentum.native_delta import (
            samples as native_samples,
            compare as compare_native,
        )

        result["native_volume_delta"] = compare_native(
            native_samples(z, meta), result["activity"]
        )
        if result["liquidity"]["metrics"].get("unverified_pairs") or result[
            "liquidity"
        ]["validation"] in ("COUNTER_MISMATCH", "INCOMPLETE_JOURNAL"):
            raise ValueError("unverified paired quote in decision archive")
        from tools.ross.trigger_diagnostics import diagnose

        diagnose(z, meta, result["natural"]["events"], previous)
        for item in result["natural"]["events"]:
            decision = instant(item["decision_utc"])
            # Never attribute a later volume observation or a different chart subscription.
            item["activity"] = max(
                (
                    a
                    for a in result["activity"]
                    if (a["symbol"], a["con_id"], a["request_id"])
                    == (item["symbol"], item["con_id"], item["chart_request"])
                    and instant(a["available"]) <= decision
                    and 0 <= decision.timestamp() - a["end"] < 10
                ),
                key=lambda a: a["end"],
                default=None,
            )
            points = result["volume"]["points"]
            item["volume"] = volume_review.evidence_at(points, item, decision)
            price_time = item["diagnostic"].get("price_ready_utc")
            if price_time:
                item["volume_at_price"] = volume_review.evidence_at(
                    points, item, instant(price_time)
                )
    return result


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
        c["triggers"] += r.get("natural", {}).get("triggers", 0)
        # Per-trigger windows can overlap. Count windows, never infer exchange downtime.
        for event in r.get("natural", {}).get("events", []):
            c["pair_" + event.get("pair_diagnosis", "UNASSESSED")] += 1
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
            if "protection_review" in comparison:
                c["protective_" + comparison["protection_review"]] += 1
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


def review(paths, prior=None):
    seen = set()
    results = []
    for data in sources(paths):
        key = sha256(data).hexdigest()
        if key in seen:
            continue
        seen.add(key)
        with ZipFile(BytesIO(data)) as z:
            m = json.loads(z.read("metadata.json"))
            result = segment(z, m, (prior or {}).get(m["ny_date"]))
            results.append(dict(result, sha256=key))
    results.sort(key=lambda x: instant(x["start"]))
    occupied = set()
    for r in results:
        samples = set(r.pop("sample_seconds"))
        if occupied.intersection(samples):
            raise ValueError("overlapping sample seconds")
        occupied.update(samples)
    minutes = volume_review.reconcile_minutes(results)
    return dict(
        execution_allowed=False,
        policy_statistics=policy_statistics(results),
        volume_comparison=minutes,
        three_source_volume=triangulate(results, minutes),
        native_delta_by_contract=native_breakdown(results),
        phase_comparison=volume_review.compare_phase_history(results),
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
    a = p.parse_args()
    print(
        json.dumps(
            review(
                a.archives,
                json.loads(a.prior_sessions.read_text()) if a.prior_sessions else None,
            ),
            allow_nan=False,
        )
    )
