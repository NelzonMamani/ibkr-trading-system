"""Offline counts from an operator ZIP. Reads only terminal/stdout.log."""
import argparse
from collections import Counter
import json
import re
from zipfile import ZipFile

from src.strategies.ross_momentum.policy.contextual_selection import compare, PillarStatus


PILLARS = ("price", "gain", "rvol", "float", "catalyst")
DECISIONS = ("BLOCKED", "RECOVER_DATA", "REJECT", "STRICT_WATCH", "CONTEXT_WATCH", "NEEDS_CONTEXT")


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate key")
    return result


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
    return data, statuses, stage, symbol.strip().upper(), cycle


def summarize(lines):
    live, legacy, issues, failures = Counter(), Counter(), Counter(), Counter()
    stages = {k: Counter() for k in ("OUTSIDE", "WATCH_ONLY", "FOCUS", "UNRECORDED")}
    evidence = {k: Counter() for k in PILLARS}
    seen, cycles, symbols = set(), set(), set()
    errors = duplicates = 0
    shadow_seen = False
    for line in lines:
        if line.startswith("[ROSS][SHADOW_ERROR]"):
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
            for name, status in statuses.items():
                evidence[name][status] += 1
        elif line.startswith("[ROSS][FOCUS][EVAL] "):
            # Old captures lack canonical denominator and unit evidence. Keep RVOL unknown.
            fields = dict(re.findall(r"(\w+)=([^\s]+)", line))
            row = dict(last_price=fields.get("price"), pct_change=fields.get("pct_change"),
                       float_shares=fields.get("float"), catalyst_status=fields.get("catalyst_status"))
            legacy[compare(row, fields)["decision"]] += 1
    return dict(source="SHADOW_V1" if shadow_seen else "LEGACY_FOCUS_ONLY" if legacy else "NO_ROWS",
                decisions=dict(live if shadow_seen else legacy), missing=dict(issues), errors=errors,
                failed=dict(failures), distinct_symbols=len(symbols), distinct_cycles=len(cycles),
                distinct_cycle_symbols=len(seen), duplicate_cycle_rows=duplicates,
                pillar_status=evidence, actual_stage=stages,
                legacy_focus_rows=sum(legacy.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive")
    with ZipFile(parser.parse_args().archive) as archive:
        with archive.open("terminal/stdout.log") as stream:
            print(json.dumps(summarize(line.decode("utf-8", "replace") for line in stream)))
