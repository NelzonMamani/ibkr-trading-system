"""Offline counts from an operator ZIP. Reads only terminal/stdout.log."""
import argparse
from collections import Counter
import json
import re
from zipfile import ZipFile

from src.strategies.ross_momentum.policy.contextual_selection import compare


def summarize(lines):
    live, legacy, issues = Counter(), Counter(), Counter()
    errors = 0
    for line in lines:
        if line.startswith("[ROSS][SHADOW_ERROR]"):
            errors += 1
        elif line.startswith("[ROSS][SHADOW_V1] "):
            result = json.loads(line.split(" ", 1)[1])
            live[result["decision"]] += 1
            issues.update(result["missing"])
        elif line.startswith("[ROSS][FOCUS][EVAL] "):
            # Old captures lack canonical denominator and unit evidence. Keep RVOL unknown.
            fields = dict(re.findall(r"(\w+)=([^\s]+)", line))
            row = dict(last_price=fields.get("price"), pct_change=fields.get("pct_change"),
                       float_shares=fields.get("float"), catalyst_status=fields.get("catalyst_status"))
            legacy[compare(row, fields)["decision"]] += 1
    return dict(source="SHADOW_V1" if live else "LEGACY_FOCUS_ONLY" if legacy else "NO_ROWS",
                decisions=dict(live or legacy), missing=dict(issues), errors=errors,
                legacy_focus_rows=sum(legacy.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive")
    with ZipFile(parser.parse_args().archive) as archive:
        with archive.open("terminal/stdout.log") as stream:
            print(json.dumps(summarize(line.decode("utf-8", "replace") for line in stream)))
