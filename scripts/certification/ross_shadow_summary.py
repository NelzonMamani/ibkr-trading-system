"""Offline counts from an operator ZIP. Reads only terminal/stdout.log."""
import argparse
from contextlib import nullcontext, redirect_stdout
from collections import Counter
import json
import re
from zipfile import ZipFile

# Keep CLI output machine-readable and exclude the runtime configuration dump.
# Library importers own their stdout and may already have active worker threads.
with redirect_stdout(None) if __name__ == "__main__" else nullcontext():
    from src.strategies.ross_momentum.policy.contextual_selection import compare, PillarStatus, EVENT_REASONS


PILLARS = ("price", "gain", "rvol", "float", "catalyst")
DECISIONS = ("BLOCKED", "RECOVER_DATA", "REJECT", "STRICT_WATCH", "CONTEXT_WATCH", "NEEDS_CONTEXT")


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate key")
    return result


def _validate_replay(data, statuses, stage):
    review = data.get("technical_review", False)
    if type(review) is not bool:
        raise ValueError("invalid review flag")
    if "replay_status" not in data:
        if review:
            raise ValueError("review without replay")
        return
    status = data["replay_status"]
    if stage != "WATCH_ONLY" or status not in ("MISSING_INPUTS", "INVALID_INPUTS", "EVALUATED", "ERROR"):
        raise ValueError("invalid watch replay")
    if type(data["technical_review"]) is not bool or type(data["shadow_focus"]) is not bool:
        raise ValueError("missing replay flags")
    chart = data["chart"]
    if status != "EVALUATED":
        if chart is not None or review or data["shadow_focus"]:
            raise ValueError("chart evidence without evaluation")
        return
    checks = ("trend", "higher_lows", "breakout", "volume_expansion", "room_after_costs")
    if not isinstance(chart, dict) or any(type(chart.get(key)) is not bool for key in checks):
        raise ValueError("invalid chart evidence")
    if review and (
        data["decision"] != "RECOVER_DATA" or data["shadow_focus"]
        or data["missing"] != ["catalyst"] or data["failed"]
        or statuses["catalyst"] not in ("UNKNOWN", "UNAVAILABLE")
        or data["pillars"]["catalyst"].get("value") not in (None, "UNKNOWN", "DATA_UNAVAILABLE", "UNAVAILABLE")
        or not all(data.get(key) is True for key in ("leader", "above_vwap", "tight_spread"))
        or not all(chart[key] for key in checks) or chart.get("trend_5m") == "DOWN"
    ):
        raise ValueError("inconsistent technical review")


def _validate_pattern_review(data):
    if "pattern_review" not in data:
        return
    report = data["pattern_review"]
    if (data.get("replay_status") != "EVALUATED" or not isinstance(report, dict)
            or report.get("execution_allowed") is not False
            or report.get("status") not in ("EVALUATED", "INELIGIBLE", "ERROR")):
        raise ValueError("invalid observational pattern report")
    if report["status"] != "EVALUATED":
        if report.get("trigger_candidates") or report.get("detected"):
            raise ValueError("candidates without review")
        return
    basis = report["cost_basis"]
    decision = data
    if basis == "OFFLINE_MODEL":
        scenarios = data["cost_scenarios"]
        if not isinstance(scenarios, dict) or set(scenarios) != {"FIXED", "TIERED_FIRST"}:
            raise ValueError("incomplete cost comparison")
        for model in scenarios.values():
            if (not isinstance(model, dict) or model.get("source") != "OFFLINE_MODEL"
                    or type(model.get("round_trip_cost")) not in (int, float)
                    or not 0 < model["round_trip_cost"] < 1e9):
                raise ValueError("invalid model estimate")
        decision = data["modeled_review"]
        if (not isinstance(decision, dict) or decision.get("round_trip_cost") !=
                max(v["round_trip_cost"] for v in scenarios.values())):
            raise ValueError("cost comparison mismatch")
    elif basis != "SUPPLIED":
        raise ValueError("missing cost basis")
    if not (decision.get("technical_review") is True or decision.get("shadow_focus") is True):
        raise ValueError("no selection for review")
    if basis == "OFFLINE_MODEL":
        _validate_replay(dict(data, technical_review=decision["technical_review"],
            shadow_focus=decision["shadow_focus"],
            chart=dict(data["chart"], room_after_costs=decision["room_after_costs"])),
            {k: v["status"] for k, v in data["pillars"].items()}, "WATCH_ONLY")
    if (decision.get("room_after_costs", data["chart"]["room_after_costs"]) is not True
            or data["pillars"]["rvol"]["status"] != "PASS"
            or not isinstance(report["trigger_candidates"], list)
            or not isinstance(report["detected"], list)):
        raise ValueError("invalid pattern eligibility")
    seen = set()
    for candidate in report["trigger_candidates"]:
        if (not isinstance(candidate, dict) or not isinstance(candidate.get("setup_id"), str)
                or candidate["setup_id"] not in report["detected"] or candidate["setup_id"] in seen
                or any(type(candidate.get(k)) not in (int, float) or not 0 < candidate[k] < 1e9
                       for k in ("trigger_level", "stop_level", "invalidation_level"))):
            raise ValueError("invalid trigger candidate")
        if "trigger_review" in candidate:
            trigger = candidate["trigger_review"]
            if (not isinstance(trigger, dict) or trigger.get("execution_allowed") is not False
                    or trigger.get("timeframe") != "10s"
                    or trigger.get("status") not in ("MISSING_EVIDENCE", "CONFIRMED", "NOT_CONFIRMED", "BLOCKED")):
                raise ValueError("invalid observational trigger review")
        if "entry_review" in candidate:
            entry = candidate["entry_review"]
            confirmed = candidate.get("trigger_review", {}).get("status") == "CONFIRMED"
            if (not isinstance(entry, dict) or "trigger_review" not in candidate
                    or entry.get("execution_allowed") is not False
                    or entry.get("status") not in ("SHADOW_ELIGIBLE", "BLOCKED")
                    or entry.get("reason") not in ("TRIGGER_UNCONFIRMED", "MISSING_PRICE_OR_COST",
                        "INVALID_ENTRY_GEOMETRY", "INSUFFICIENT_ROOM", "COST_ADJUSTED_ROOM")
                    or (entry["status"] == "SHADOW_ELIGIBLE") != (entry["reason"] == "COST_ADJUSTED_ROOM")
                    or confirmed == (entry["reason"] == "TRIGGER_UNCONFIRMED")):
                raise ValueError("invalid observational entry review")
        seen.add(candidate["setup_id"])


def _parse(line):
    data = json.loads(line.split(" ", 1)[1], object_pairs_hook=_unique)
    if data["decision"] not in DECISIONS or set(data["pillars"]) != set(PILLARS):
        raise ValueError("unknown shadow record")
    statuses = {k: PillarStatus(data["pillars"][k]["status"]).value for k in PILLARS}
    for key, allowed in (("failed", {"FAIL"}), ("missing", {"INVALID", "UNKNOWN", "STALE", "UNAVAILABLE"})):
        expected = [k for k in PILLARS if statuses[k] in allowed]
        if not isinstance(data[key], list) or sorted(data[key]) != sorted(expected):
            raise ValueError("inconsistent evidence")
    symbol = data["symbol"]
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("missing symbol")
    cycle = data.get("cycle")
    if cycle is not None and (type(cycle) is not int or cycle < 0):
        raise ValueError("invalid cycle")
    stage = "UNRECORDED"
    if "watched" in data or "focused" in data:
        if type(data["watched"]) is not bool or type(data["focused"]) is not bool:
            raise ValueError("invalid stage")
        if data["focused"] and not data["watched"]:
            raise ValueError("focus outside watchlist")
        stage = "FOCUS" if data["focused"] else "WATCH_ONLY" if data["watched"] else "OUTSIDE"
    if "event_reasons" in data:
        reasons = data["event_reasons"]
        if (not isinstance(reasons, list) or not reasons or
                any(not isinstance(v, str) or v not in EVENT_REASONS for v in reasons)
                or len(set(reasons)) != len(reasons) or ("NO_DECISION" in reasons and len(reasons) > 1)):
            raise ValueError("invalid event reasons")
    _validate_replay(data, statuses, stage)
    _validate_pattern_review(data)
    return data, statuses, stage, symbol.strip().upper(), cycle


def _source_attempts(line):
    """Count recorded attempts, never infer article quality from HTTP status."""
    sources = json.loads(line.split(" ", 1)[1], object_pairs_hook=_unique)["sources"]
    if not isinstance(sources, list):
        raise ValueError("invalid sources")
    result = Counter()
    for item in sources:
        if not isinstance(item, dict) or type(item.get("attempted")) is not bool:
            raise ValueError("invalid source attempt")
        if not item["attempted"]:
            continue
        group = item.get("source_group")
        if group not in ("FAST_TRADING", "PREP_EXTENDED", "ROSS_ISSUER_QUERY"):
            group = "OTHER"
        code = item.get("failure_code")
        if not code and item.get("status") == "available":
            result[group, "AVAILABLE"] += 1
        elif isinstance(code, str) and re.fullmatch(r"HTTP_[1-5][0-9]{2}", code):
            result[group, code] += 1
        else:
            result[group, "OTHER_FAILURE"] += 1
    return result


class _Scans:
    """Pair serial Ross scanner summaries independently of shadow rows."""

    def __init__(self):
        self.sessions = {}
        self.started = self.completed = 0
        self.active = False

    def feed(self, line):
        if line.startswith("[SCANNER][ENTRY]"):
            self.active = line.split()[1:2] == ["strategy=ROSS_MOMENTUM"]
            self.started += int(self.active)
            self.focus = None
            self.markers = Counter()
        elif self.active and line.startswith("[ROSS][FOCUS][SUMMARY]"):
            match = re.fullmatch(
                r"evaluated=([0-9]{1,6}) accepted=([0-9]{1,6}) rejected=([0-9]{1,6}) ranked_out=([0-9]{1,6})",
                line.partition(" ")[2].strip())
            if not match or self.focus is not None:
                self.active = False
                return
            self.focus = tuple(map(int, match.groups()))
        elif self.active and line.startswith("[SCANNER][SUMMARY]"):
            self.active = False
            match = re.match(
                r"session=(PRE|RTH|RTH_OPEN|RTH_MID|RTH_LATE|AH) candidates=([0-9]{1,6}) survivors=[0-9]{1,6} watchlist=([0-9]{1,6})(?:\s|$)",
                line.partition(" ")[2])
            if not match or self.focus is None:
                return
            session, candidates, watched = match.groups()
            evaluated, accepted, rejected, ranked_out = self.focus
            if evaluated != int(watched) or evaluated != accepted + rejected + ranked_out:
                return
            self.completed += 1
            totals = self.sessions.setdefault(session, Counter())
            totals.update(scans=1, candidates=int(candidates), watchlist=evaluated,
                          accepted=accepted, rejected=rejected, ranked_out=ranked_out)
            totals.update(self.markers)
        elif self.active and line.startswith(("[SCANNER][DROP] ", "[SCANNER][FOCUS_DROP] ")):
            # Marker occurrences can overlap. They are not unique rejected symbols.
            reason = line.partition(" reason=")[2].partition(" ")[0].strip()
            if reason not in ("DROP_FLOAT_MAX", "DROP_FLOAT_UNKNOWN", "DROP_NO_CATALYST",
                              "DROP_CATALYST_UNAVAILABLE", "DROP_CATALYST_UNKNOWN",
                              "DROP_PCT_CHANGE", "DROP_RVOL_DISCOVERY", "DROP_SNAPSHOT_TIMEOUT",
                              "DROP_STALE_MARKET_DATA", "DROP_MISSING_RVOL", "DROP_PRICE_RANGE"):
                reason = "OTHER"
            stage = "focus" if line.startswith("[SCANNER][FOCUS_DROP]") else "scanner"
            self.markers[f"{stage}_markers_{reason}"] += 1


def _watch_evidence(output, symbol, data, unit_reason):
    """Count watch observations only. A replay trigger is never an operational intent."""
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,9}", symbol):
        return
    record = output.setdefault(symbol, dict(
        shadow_decisions=Counter(), failed_pillars=Counter(), unmet_chart_checks=Counter(),
        entry_reasons_by_cost_basis={"SUPPLIED": Counter(), "OFFLINE_MODEL": Counter()},
        watch_rows=0, actual_focus_drops=Counter(), missing_pillars=Counter(),
        unverified_volume_units=Counter(), chart_replay=Counter(), evidence_needed=Counter(),
        pattern_review=Counter(), trigger_reviews_by_cost_basis={"SUPPLIED": Counter(), "OFFLINE_MODEL": Counter()},
    ))
    record["watch_rows"] += 1
    drop = data.get("actual_drop")
    if drop not in ("DROP_NO_CATALYST", "DROP_CATALYST_UNAVAILABLE", "DROP_CATALYST_UNKNOWN",
                    "DROP_PCT_CHANGE_FOCUS", "DROP_MISSING_RVOL", "DROP_RVOL_FOCUS",
                    "DROP_FLOAT_UNKNOWN", "DROP_FLOAT_MAX", "DROP_SPREAD",
                    "DROP_MISSING_SPREAD", "DROP_STALE_MARKET_DATA"):
        drop = "OTHER_OR_UNRECORDED"
    record["actual_focus_drops"][drop] += 1
    record["missing_pillars"].update(data["missing"])
    record["shadow_decisions"][data["decision"]] += 1
    record["failed_pillars"].update(data["failed"])
    if data.get("replay_status") == "EVALUATED":
        record["unmet_chart_checks"].update(
            key for key in ("trend", "higher_lows", "breakout", "volume_expansion", "room_after_costs")
            if data["chart"][key] is False)
    gaps = record["evidence_needed"]
    rvol = data["pillars"]["rvol"]
    if rvol.get("volume_issue", rvol.get("reason")) == "UNVERIFIED_UNITS":
        record["unverified_volume_units"][unit_reason or "NOT_RECORDED"] += 1
        gaps["VERIFY_SAME_CONTRACT_VOLUME_UNITS"] += 1
    elif "rvol" in data["missing"]:
        gaps["CHECK_RVOL_SOURCE_AND_BASELINE"] += 1
    if rvol.get("baseline_review") is True or rvol.get("reason") == "BASELINE_REVIEW":
        gaps["REVIEW_SMALL_RVOL_BASELINE"] += 1
    if "float" in data["missing"]:
        gaps["CHECK_FLOAT_SOURCE_AND_TIME"] += 1
    if "catalyst" in data["missing"]:
        gaps["CHECK_ISSUER_COVERAGE"] += 1
    status = data.get("replay_status", "NOT_RECORDED")
    record["chart_replay"][status] += 1
    if status != "EVALUATED":
        gaps["CHECK_COMPLETED_1M_INPUTS"] += 1
    review = data.get("pattern_review", {})
    record["pattern_review"][review.get("status", "NOT_RECORDED")] += 1
    if review.get("status") == "EVALUATED":
        counts = record["trigger_reviews_by_cost_basis"][review["cost_basis"]]
        for item in review["trigger_candidates"]:
            entries = record["entry_reasons_by_cost_basis"][review["cost_basis"]]
            entries[item.get("entry_review", {}).get("reason", "NOT_RECORDED")] += 1
            counts[item.get("trigger_review", {}).get("status", "NOT_RECORDED")] += 1
        if any(item.get("trigger_review", {}).get("status") == "MISSING_EVIDENCE"
               for item in review["trigger_candidates"]):
            gaps["CHECK_10S_TRIGGER_EVIDENCE"] += 1


def summarize(lines, *, include_symbols=False):
    scans = _Scans()
    by_symbol = {}
    live, legacy, issues, failures = Counter(), Counter(), Counter(), Counter()
    stages = {k: Counter() for k in ("OUTSIDE", "WATCH_ONLY", "FOCUS", "UNRECORDED")}
    evidence = {k: Counter() for k in PILLARS}
    seen, cycles, symbols = set(), set(), set()
    errors = duplicates = 0
    event_counts = {k: Counter() for k in stages}
    attempts = Counter()
    acquisition = Counter()
    watch_replays, watch_missing = Counter(), Counter()
    review_count = 0
    candidate_counts = {"OFFLINE_MODEL": Counter(), "SUPPLIED": Counter()}
    unit_reasons = Counter()
    volume_reasons = {k: Counter() for k in stages}
    malformed_news = 0
    shadow_seen = False
    for line in lines:
        scans.feed(line)
        if line.startswith("[NEWS][RETRIEVAL_DIAGNOSTICS] "):
            try:
                attempts.update(_source_attempts(line))
            except (TypeError, ValueError, KeyError, IndexError, RecursionError):
                malformed_news += 1
        elif line.startswith("[ROSS][SHADOW_ERROR]"):
            shadow_seen = True
            errors += 1
        elif line.startswith("[ROSS][SHADOW_V1]"):
            shadow_seen = True
            try:
                result, statuses, stage, symbol, cycle = _parse(line)
            except (TypeError, ValueError, KeyError, IndexError, RecursionError):
                errors += 1
                continue
            if cycle is not None:
                cycles.add(cycle)
                if (cycle, symbol) in seen:
                    duplicates += 1
                seen.add((cycle, symbol))
            symbols.add(symbol)
            live[result["decision"]] += 1
            issues.update(result["missing"])
            failures.update(result["failed"])
            stages[stage][result["decision"]] += 1
            if stage == "WATCH_ONLY":
                watch_replays[result.get("replay_status", "NOT_RECORDED")] += 1
                combination = "+".join(k for k in PILLARS if k in result["missing"])
                watch_missing[combination or "NONE"] += 1
                review_count += int(result.get("technical_review") is True)
                review = result.get("pattern_review", {})
                if review.get("status") == "EVALUATED":
                    candidate_counts[review["cost_basis"]].update(
                        item["setup_id"] for item in review["trigger_candidates"])
                reason = result["pillars"]["rvol"].get("unit_unverified_reason")
                if isinstance(reason, str) and re.fullmatch(r"ROSS_VOLUME_[A-Z0-9_]{1,68}", reason):
                    unit_reasons[reason] += 1
                else:
                    reason = None
                if include_symbols:
                    _watch_evidence(by_symbol, symbol, result, reason)
            # Older stale rows lost their underlying volume reason. Don't infer it.
            rvol = result["pillars"]["rvol"]
            reason = rvol.get("volume_issue", rvol.get("reason"))
            if reason in ("UNVERIFIED_UNITS", "BASELINE_REVIEW", "BASELINE_UNRESOLVED",
                          "VOLUME_MISSING", "RVOL_SOURCE", "PHASE_RVOL_MISMATCH",
                          "PHASE_BASELINE_MISMATCH", "ROSS_RVOL_ADV20_WINDOW_MISMATCH",
                          "ROSS_RVOL_ADV20_VALUE_MISMATCH"):
                volume_reasons[stage][reason] += 1
            elif statuses["rvol"] not in ("PASS", "FAIL"):
                volume_reasons[stage]["OTHER_OR_UNRECORDED"] += 1
            event_counts[stage].update(result.get("event_reasons", ["NOT_RECORDED"]))
            for name, status in statuses.items():
                evidence[name][status] += 1
        elif line.startswith("[ROSS][FOCUS][EVAL] "):
            # Old captures lack canonical denominator and unit evidence. Keep RVOL unknown.
            fields = dict(re.findall(r"(\w+)=([^\s]+)", line))
            # Count evaluations separately from completed scans and unique tickers.
            reason = fields.get("acquisition_reason")
            if reason not in ("acquisition_unavailable", "partial_or_unknown_source_coverage",
                              "acquisition_receipt_expired_or_incompatible", "budget_exhausted",
                              "acquisition_available", "acquisition_not_verified"):
                reason = "OTHER_OR_UNRECORDED"
            acquisition[reason] += 1
            row = dict(last_price=fields.get("price"), pct_change=fields.get("pct_change"),
                       float_shares=fields.get("float"), catalyst_status=fields.get("catalyst_status"))
            legacy[compare(row, fields)["decision"]] += 1
    summary = dict(source="SHADOW_V1" if shadow_seen else "LEGACY_FOCUS_ONLY" if legacy else "NO_ROWS",
                decisions=dict(live if shadow_seen else legacy), missing=dict(issues), errors=errors,
                failed=dict(failures), distinct_symbols=len(symbols), distinct_cycles=len(cycles),
                distinct_cycle_symbols=len(seen), duplicate_cycle_rows=duplicates,
                pillar_status=evidence, actual_stage=stages, event_reasons_by_stage=event_counts,
                watch_only_replay_status=watch_replays, watch_only_missing_combinations=watch_missing,
                watch_only_trigger_candidates_by_cost_basis=candidate_counts,
                watch_only_unverified_unit_reasons=unit_reasons,
                watch_only_technical_review_occurrences=review_count,
                paired_scans_by_session=scans.sessions, unpaired_ross_starts=scans.started - scans.completed,
                focus_acquisition_occurrences=acquisition, volume_issues_by_stage=volume_reasons,
                news_diagnostic_errors=malformed_news,
                source_attempts={group: {code: count for (g, code), count in attempts.items() if g == group}
                                 for group in sorted({g for g, _ in attempts})},
                legacy_focus_rows=sum(legacy.values()))
    if include_symbols:
        summary["watch_only_evidence_by_symbol"] = by_symbol
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive")
    parser.add_argument("--include-symbols", action="store_true",
                        help="Include local per-ticker watch diagnostics. Default output omits symbols.")
    args = parser.parse_args()
    with ZipFile(args.archive) as archive:
        with archive.open("terminal/stdout.log") as stream:
            print(json.dumps(summarize((line.decode("utf-8", "replace") for line in stream),
                                       include_symbols=args.include_symbols)))
