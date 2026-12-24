def trigger_files(results):
    """Render a slot's confirmed events. SIM outcomes never create triggers."""
    import calendar
    import csv
    import io
    import json
    from collections import Counter, defaultdict
    from datetime import datetime, timedelta, timezone

    def uk(value):
        if not value:
            return ""
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if t.utcoffset() is None:
            return ""
        t = t.astimezone(timezone.utc)

        def change(month):
            end = t.replace(month=month, day=calendar.monthrange(t.year, month)[1],
                            hour=1, minute=0, second=0, microsecond=0)
            return end - timedelta(days=(end.weekday()+1) % 7)

        offset = int(change(3) <= t < change(10))
        return t.astimezone(timezone(timedelta(hours=offset))).isoformat(timespec="seconds")

    def cell(value):
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    e1, e3 = io.StringIO(newline=""), io.StringIO(newline="")
    selection, management = csv.writer(e1), csv.writer(e3)
    keys = ("price", "gain_pct", "volume", "rvol", "float_shares", "catalyst")
    timing = io.StringIO(newline="")
    entries = csv.writer(timing)
    stages = ("close_to_review_s", "review_s", "review_to_book_s", "book_to_snapshot_s",
              "close_to_snapshot_s")
    entries.writerow(["decision_uk", "symbol", "con_id", "event_id", "state", *stages])
    raw_fields = ("basis", "raw_volume", "raw_total", "fractional_days", "ratio", "at_least_5x")
    clock_fields = ("phase", "market_minute_ny", "sessions", "prior_total", "ratio", "at_least_5x")
    states = ("float_status", "volume_status", "rvol_status", "news_status", "news_receipt")
    # Use exact observation instants across replay workers, never rounded UK labels.
    watch_groups = defaultdict(dict)
    selection.writerow(["decision_uk", "symbol", "con_id", "request_id", "rank", "state",
                        *[col for k in keys for col in (k, k+"_status")], "reasons",
                        *["matched_clock_"+k for k in clock_fields],
                        *["rvol_study_"+k for k in raw_fields], *["evidence_"+k for k in states],
                        "watch_tier", "watch_exception", "watch_reason"])
    coverage_fields = ("valid_observations", "last_observed_utc", "missing_observation_seconds",
                       "max_observation_gap_s", "exit_observation_gap_s", "missing_seconds_before_exit",
                       "reconnect_count", "exit_after_reconnect", "resubscription_count",
                       "entry_connection_epoch", "last_connection_epoch")
    management.writerow(["decision_uk", "symbol", "con_id", "experiment", "family", "event_id",
                         "state", "entry_uk", "ask_cents", "initial_stop_cents", "active_stop_cents",
                         "trail_raises", "exit_uk", "exit_reason", "bid_cents", "gross_cents",
                         "exit_stop_cents", "stop_shortfall_cents", *coverage_fields,
                         "initial_risk_cents", "realised_r", "loss_beyond_1r_cents", "exit_review",
                         "entry_utc", "exit_utc", "timeout_due_utc", "open_reason",
                         "exit_bid_to_snapshot_s", "timeout_to_bid_s"])
    tutorial = io.StringIO(newline="")
    exits = csv.writer(tutorial)
    study_fields = ("state", "exit_reason", "observed_exit", "coverage", "comparison_ready",
                    "signal_received_utc", "signal_interval_seconds", "signal_volume",
                    "bar_delivery_s", "signal_to_bid_s", "bid_to_snapshot_s",
                    "reference_green_volume", "prior_low", "upper_wick_ratio", "hold_seconds",
                    "exit_utc", "bid_cents", "gross_r", "missing_observation_seconds", "reconnect_count")
    exits.writerow(["decision_uk", "symbol", "con_id", "event_id", "family", "policy", *study_fields])
    paired = io.StringIO(newline="")
    reviews = csv.writer(paired)
    review_fields = ("exit_reason", "hold_seconds", "gross_r", "giveback_r", "adverse_r", "one_cent_worse_r")
    reviews.writerow(["decision_uk", "symbol", "con_id", "event_id", "family", "status", "policy",
                      *review_fields, "volume_minus_close_r", "extra_hold_seconds"])
    audit = io.StringIO(newline="")
    policies = csv.writer(audit)
    policy_fields = ("state", "candidate_request_id", "candidate_utc", "issue", "protection_reason", "entry_utc", "entry_bid_cents",
                     "ask_cents", "stop_cents", "spread_cents", "initial_risk_cents", "spread_r",
                     "bid_stop_buffer_cents", "active_stop_cents", "exit_utc", "exit_reason",
                     "bid_cents", "stop_shortfall_cents", "gross_cents", "gross_r",
                     "observed_mfe_r", "observed_mae_r", "missing_observation_seconds", "reconnect_count")
    policies.writerow(["decision_uk", "symbol", "con_id", "experiment", "event_id", "family",
                       "comparison_state", "policy", "selection_reasons", *policy_fields])
    comparison = io.StringIO(newline="")
    comparisons = csv.writer(comparison)
    columns_abcd = ("state", "trigger_cents", "stop_cents", "target_cents", "observed_bars",
                    "bar_start_utc", "bar_close_cents", "exit_utc", "exit_reason", "bid_cents",
                    "gross_cents", "missing_observation_seconds", "issue")
    comparisons.writerow(["symbol", "con_id", "event_id", "entry_utc", "ask_cents",
                          "baseline_state", "baseline_exit", "baseline_gross_cents", *columns_abcd])
    events, outcomes, raw = {}, {}, []
    counts, detections = Counter(), set()
    coverage = []
    # Only contracts actually present in the replay are observable here.
    # Track independent, retrospective and conditional paths separately.
    checks = defaultdict(Counter)
    event_ids = defaultdict(lambda: defaultdict(set))
    gaps = defaultdict(set)
    vetoes = defaultdict(set)

    def observe(row, lane, state, event):
        contract = row.get("symbol"), row.get("con_id")
        if not contract[0] or type(contract[1]) is not int or contract[1] <= 0:
            return
        c = checks[contract]
        if lane == "E2_TRIGGER" and state == "TRIGGERED" and event:
            event_ids[contract][row.get("source")].add(event)
        if lane == "E2_COVERAGE":
            if (state == "MEASURED" and all(type(row.get(k)) is int and row[k] >= 0
                                            for k in ("evaluated_closes", "failed_attempts"))):
                c["closes"] += row["evaluated_closes"]
                c["failures"] += row["failed_attempts"]
                if not row["evaluated_closes"]:
                    gaps[contract].add("NO_EVALUATED_CLOSE")
            else:
                gaps[contract].add("INCOMPLETE_SWEEP")
        if lane == "E2_SYMBOL":
            if state == "EVALUATED":
                c["independent"] += 1
            else:
                gaps[contract].add(state or "UNKNOWN_REVIEW_STATE")
        if lane == "E2_HISTORICAL_ONLY":
            if state in ("EVALUATED", "BAR_REVIEW"):
                c["historical"] += 1
            elif state == "BLOCKED":
                gaps[contract].add("HISTORICAL_BLOCK")
        if lane == "E1_E2_E3_SHADOW":
            if "patterns" in row:
                c["conditional"] += 1
            if state in ("NO_FRESH_COMPLETE_QUOTE", "NO_PRIOR_HISTORY", "BLOCKED"):
                gaps[contract].add("SHADOW_" + state)
        if lane in ("E2_SYMBOL", "E2_HISTORICAL_ONLY", "E1_E2_E3_SHADOW"):
            vetoes[contract].update(row.get("risk_off", ()))
            if any(p.get("trigger_error") for p in row.get("patterns", ())):
                gaps[contract].add("TRIGGER_ERROR")
        if row.get("handoff") == "RISK_OFF" or state == "RISK_OFF":
            gaps[contract].add("RISK_OFF_VETO")

    handoff = io.StringIO(newline="")
    decisions = csv.writer(handoff)
    decisions.writerow(["decision_uk", "symbol", "con_id", "request_id", "lane", "state",
                        "selection_reasons", "detected", "chart_events", "risk_off", "issue"])
    for line in results.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        lane, state, key = row.get("lane"), row.get("state"), row.get("event_id")
        counts[(lane, state)] += 1
        observe(row, lane, state, key)
        identity = [uk(row.get("decision_utc") or row.get("entry_utc") or row.get("candidate_utc")), row.get("symbol"), row.get("con_id")]
        if lane in ("E1_E2_E3_SHADOW", "CATALYST_UNKNOWN_STUDY"):
            detected = sorted({p["id"] for p in row.get("patterns", ()) if p.get("detected")})
            decisions.writerow([cell(v) for v in [*identity, row.get("request_id"), lane, state,
                " | ".join(row.get("reasons", ())), " | ".join(detected),
                " | ".join(e["event_id"] for e in row.get("triggers", ())),
                " | ".join(row.get("risk_off", ())), row.get("issue")]])
        if lane == "FOCUS_STREAM_SIM":
            measured = row.get("entry_timing") or {}
            entries.writerow([cell(v) for v in [*identity, key, state, *(measured.get(k) for k in stages)]])
            for mode, study in row.get("tutorial_exits", {}).items():
                exits.writerow([cell(v) for v in [*identity, key, row.get("family"), mode,
                                                 *(study.get(k) for k in study_fields)]])
        if lane == "FOCUS_STREAM_SIM" and "exit_review" in row:
            review = row["exit_review"]
            for mode, metrics in (review["policies"] or {"": {}}).items():
                reviews.writerow([cell(v) for v in [
                    *identity, key, row.get("family"), review["status"], mode,
                    *(metrics.get(f) for f in review_fields),
                    review.get("volume_minus_close_r") if mode == "RED_VOLUME_OR_TAIL" else None,
                    review.get("extra_hold_seconds") if mode == "RED_VOLUME_OR_TAIL" else None]])
        if lane == "E1_SELECTION":
            study = (row.get("ross_preferences") or {}).get("raw_rvol_study") or {}
            clock = (row.get("ross_preferences") or {}).get("matched_clock_rvol") or {}
            evidence = (row.get("ross_preferences") or {}).get("evidence_states") or {}
            watch = (row.get("ross_preferences") or {}).get("watchlist_review") or {}
            tier = watch.get("tier")
            exception = "|".join(watch.get("exceptions", []))
            if (tier in ("STANDARD", "FLEX") and row.get("execution_allowed") is False
                    and watch.get("execution_allowed") is False and row.get("manual_symbol") is False
                    and row.get("decision_utc") and type(row.get("con_id")) is int
                    and type(row.get("rank")) is int and 1 <= row["rank"] <= 50):
                group = watch_groups[row["decision_utc"]]
                cid = row["con_id"]
                candidate = (tier == "FLEX", row["rank"], cid, row["symbol"], tier, exception)
                group[cid] = candidate if cid not in group or group[cid] == candidate else None
            fields = [row.get("pillars", {}).get(k, {}).get(field)
                      for k in keys for field in ("value", "status")]
            selection.writerow([cell(x) for x in [*identity, row.get("request_id"), row.get("rank"),
                                                    state, *fields, " | ".join(row.get("reasons", [])),
                                                    *(clock.get(k) for k in clock_fields),
                                                    *(study.get(k) for k in raw_fields), *(evidence.get(k) for k in states),
                                                    tier, exception, watch.get("reason")]])
        if lane in ("SEQUENTIAL_SIM", "E3_DIRECT_SIM", "FOCUS_STREAM_SIM"):
            if lane in ("E3_DIRECT_SIM", "FOCUS_STREAM_SIM"):
                group = row.get("exit_comparison") or {}
                outcomes_by_policy = group.get("outcomes") or {"": row}
                for policy, detail in outcomes_by_policy.items():
                    # Keep blocked decisions visible, but never attach a
                    # hypothetical policy or a return to a missing entry.
                    policies.writerow([cell(v) for v in [
                        *identity, lane, key, row.get("family"), group.get("state", "NOT_COMPARED"),
                        policy, " | ".join(row.get("reasons", [])),
                        *(detail.get(field) for field in policy_fields)]])
            raises = sum(e.get("kind") == "TRAIL_RAISED" for e in row.get("stop_events", []))
            management.writerow([cell(x) for x in [
                *identity, lane, row.get("family"), key, state, uk(row.get("entry_utc")),
                row.get("ask_cents"), row.get("stop_cents"), row.get("active_stop_cents"),
                raises, uk(row.get("exit_utc")), row.get("exit_reason"),
                row.get("bid_cents"), row.get("gross_cents"),
                row.get("exit_stop_cents"), row.get("stop_shortfall_cents"),
                *(row.get(k) for k in coverage_fields), *exit_review(row),
                *(row.get(k) for k in ("entry_utc", "exit_utc", "timeout_due_utc", "open_reason",
                                      "exit_bid_to_snapshot_s", "timeout_to_bid_s"))]])
        if lane == "E2_COVERAGE":
            coverage.append(row)
        if lane == "SEQUENTIAL_SIM" and key:
            outcomes.setdefault(key, []).append(row)
        if lane in ("E2_SYMBOL", "E2_HISTORICAL_ONLY", "E1_E2_E3_SHADOW"):
            for pattern in row.get("patterns", ()):
                if pattern.get("detected"):
                    detections.add((row.get("con_id"), pattern.get("id"), pattern.get("family")))
        if lane != "E2_TRIGGER" or state != "TRIGGERED" or not key:
            continue
        raw.append(line + "\n")
        events.setdefault(key, []).append(row)

    columns = ("bar_close_uk", "symbol", "family", "setup_id", "timeframe", "trigger_cents",
               "stop_cents", "source", "decision_uk", "sim_state", "ask_cents", "bid_cents",
               "gross_cents", "event_id", "con_id", "bar_close_utc", "decision_utc")
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(columns)
    families = Counter()
    historical_only = linked = conflicts = 0
    for key, group in sorted(events.items(), key=lambda x: x[1][0].get("bar_close_utc", "")):
        sources = sorted({r["source"] for r in group})
        historical_only += sources == ["E2_HISTORICAL_ONLY"]
        event = min(group, key=lambda r: (r["source"] == "E2_HISTORICAL_ONLY", r["decision_utc"]))
        families[event["family"]] += 1
        candidates = outcomes.get(key, [])
        sim = {}
        if candidates:
            # Repeated identical receipts are harmless. Never let a second,
            # contradictory result overwrite a trade or attach another stock.
            candidate = candidates[0]
            if (any(row != candidate for row in candidates)
                    or any(row.get(field, event[field]) != event[field]
                           for row in [candidate, *group]
                           for field in ("symbol", "con_id", "family"))
                    or "E1_E2_E3_SHADOW" not in sources):
                conflicts += 1
                sim = {"state": "LINK_CONFLICT"}
            else:
                linked += 1
                sim = candidate
        if sim.get("abcd_comparison"):
            study = sim["abcd_comparison"]
            comparisons.writerow([cell(v) for v in [event["symbol"], event["con_id"], key,
                sim.get("entry_utc"), sim.get("ask_cents"), sim.get("state"), sim.get("exit_reason"),
                sim.get("gross_cents"), *(study.get(k) for k in columns_abcd)]])
        detail = dict(event, source=" | ".join(sources), sim_state=sim.get("state", "NO_LINKED_SIM"),
                      bar_close_uk=uk(event["bar_close_utc"]), decision_uk=uk(event["decision_utc"]))
        for field in ("ask_cents", "bid_cents", "gross_cents"):
            detail[field] = sim.get(field)
        writer.writerow([cell(detail.get(k)) for k in columns])

    coverage_csv = io.StringIO(newline="")
    report = csv.writer(coverage_csv)
    report.writerow(["symbol", "con_id", "coverage", "independent_reviews", "historical_closes",
                     "failed_close_attempts", "conditional_reviews", "unique_triggers",
                     "independent_triggers", "historical_triggers", "conditional_triggers",
                     "risk_off_detectors", "warnings"])
    statuses = Counter()
    for contract, c in sorted(checks.items()):
        sources = event_ids[contract]
        unique = set().union(*sources.values())
        warnings = gaps[contract]
        if c["independent"] or sources["E2_SYMBOL"]:
            status = "INDEPENDENT_EVALUATED"
        elif c["closes"] or c["historical"] or sources["E2_HISTORICAL_ONLY"]:
            status = "HISTORICAL_EVALUATED"
        elif c["conditional"] or sources["E1_E2_E3_SHADOW"]:
            status = "CONDITIONAL_ONLY"
        elif "NO_COMPLETE_HISTORY_PAIR" in warnings:
            status = "NO_COMPLETE_HISTORY_PAIR"
        elif warnings & {"INVALID_HISTORY_CLOCK", "HISTORY_OR_REGISTRY_BLOCK",
                         "HISTORICAL_BLOCK", "INCOMPLETE_SWEEP"} or c["failures"]:
            status = "BLOCKED"
        else:
            status = "NO_EVALUATION_RECORDED"
        statuses[status] += 1
        # Blank means no measured sweep. Zero means a measured but empty sweep.
        report.writerow([cell(v) for v in [
            *contract, status, c["independent"], c.get("closes"), c.get("failures"),
            c["conditional"], len(unique), len(sources["E2_SYMBOL"]),
            len(sources["E2_HISTORICAL_ONLY"]), len(sources["E1_E2_E3_SHADOW"]),
            " | ".join(sorted(vetoes[contract])), " | ".join(sorted(warnings))]])

    summary = dict(coverage=coverage, coverage_by_contract_status=dict(statuses),
                   trigger_count=len(events), historical_only_count=historical_only,
                   triggered_by_family=dict(families), linked_sim_count=linked,
                   link_conflict_count=conflicts, unmatched_sim_count=len(outcomes.keys() - events.keys()),
                   detected_contract_patterns=len(detections), trigger_source_rows=len(raw),
                   status="TRIGGERS_CAPTURED" if events else "NO_CAPTURED_TRIGGERS" if counts else "NO_REPLAY_ROWS",
                   replay_counts={f"{lane} / {state}": n for (lane, state), n in counts.items()},
                   execution_allowed=False)
    watch_file = io.StringIO(newline="")
    watch_writer = csv.writer(watch_file)
    watch_writer.writerow(["decision_utc", "watch_rank", "scanner_rank", "con_id", "symbol",
                           "tier", "exception", "execution_allowed"])
    for at, group in sorted(watch_groups.items()):
        ranked = sorted(item for item in group.values() if item is not None)
        for position, (_, rank, cid, symbol, tier, exception) in enumerate(ranked[:15], 1):
            watch_writer.writerow([cell(at), position, rank, cid, cell(symbol), tier, exception, False])
    return {"engine1_selection.csv": e1.getvalue(),
            "ross_watchlist_review.csv": watch_file.getvalue(),
            "ross_entry_timing.csv": timing.getvalue(),
            "ross_handoff.csv": handoff.getvalue(),
            "engine3_abcd_comparison.csv": comparison.getvalue(),
            "engine3_decisions.csv": audit.getvalue(),
            "engine3_paired_exits.csv": paired.getvalue(),
            "engine3_tutorial_exits.csv": tutorial.getvalue(),
            "engine3_management.csv": e3.getvalue(),
            "engine2_coverage.csv": coverage_csv.getvalue(),
            "engine2_triggers.csv": output.getvalue(),
            "engine2_triggers.jsonl": "".join(raw),
            "engine2_summary.json": json.dumps(summary, sort_keys=True, indent=2) + "\n"}


def exit_review(row):
    """Separate adverse price gaps from unknown outcomes. Never impute a fill."""
    ask, stop = row.get("ask_cents"), row.get("stop_cents")
    if not (type(ask) is int and type(stop) is int and 0 < stop < ask):
        return None, None, None, "NO_VALID_ENTRY"
    risk = ask - stop
    if row.get("state") == "ENTRY_BLOCKED":
        return None, None, None, "ENTRY_BLOCKED"
    if row.get("state") != "FLAT":
        return risk, None, None, "UNRESOLVED"
    bid = row.get("bid_cents")
    if type(bid) is not int or bid <= 0 or bid - ask != row.get("gross_cents"):
        return risk, None, None, "INCONSISTENT_EXIT"
    beyond = max(0, stop - bid)
    flags = []
    if beyond:
        flags.append("LOSS_BEYOND_1R")
    if row.get("stop_shortfall_cents", 0) and row["stop_shortfall_cents"] > 0:
        flags.append("STOP_SHORTFALL")
    # Older archives used exit_after_reconnect only for the first recovered quote.
    if (row.get("missing_observation_seconds") or row.get("reconnect_count")
            or row.get("resubscription_count") or row.get("exit_after_reconnect")):
        flags.append("COVERAGE_GAP")
    # A short final interval cannot certify the entire observation path.
    def long_gap(field):
        value = row.get(field)
        return type(value) in (int, float) and value > 2

    if long_gap("exit_observation_gap_s"):
        flags.append("EXIT_GAP_GT_2S")
    elif long_gap("max_observation_gap_s"):
        flags.append("PATH_GAP_GT_2S")
    return risk, (bid - ask) / risk, beyond, "|".join(flags) or "OBSERVED"
