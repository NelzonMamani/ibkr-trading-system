"""Print a local report from normalized market windows. Never contact a broker."""

import argparse
import csv
import gzip
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .context import historical
from .replay import paired, scan
from .selection import Event, Selection
from .support import entry_support


def at(value):
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        raise ValueError("timestamp must include time zone")
    return (instant - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)


def events(path):
    with gzip.open(path, "rt", encoding="utf-8-sig") as f:
        for x in csv.DictReader(f):
            if x["frozen_utc"]:
                yield Event(
                    x["segment"],
                    x["symbol"],
                    int(x["con_id"]),
                    at(x["frozen_utc"]),
                    *(
                        x[k] == "True"
                        for k in ("pillar_match", "scanner_fresh", "quote_valid")
                    )
                )


def replay(directory, decisions, tight=False):
    index = Selection(events(decisions))
    meta = json.loads((directory / "inventory.json").read_bytes())["segments"]
    counts = Counter()
    out = []
    seen = set()
    support = {}
    for seg, m in sorted(meta.items(), key=lambda pair: pair[1]["start"]):
        if len(seg) != 64 or any(c not in "0123456789abcdef" for c in seg):
            raise ValueError("invalid segment key")
        if m["phase"] not in ("PRE", "RTH", "AH"):
            continue
        counts["segments"] += 1
        with gzip.open(directory / "replay" / (seg + ".gz")) as f:
            rows = list(map(json.loads, f))
            peers = defaultdict(dict)
            for (ep, s, c), _, bars, _ in rows:
                peers[ep][c] = bars
            for (ep, s, c), q, bars, tr in rows:
                key = seg, ep, s, c
                if key in seen:
                    raise ValueError("duplicate channel")
                seen.add(key)
                counts.update(quotes=len(q), bars=len(bars), trades=len(tr))
                for obs in scan(
                    index,
                    seg,
                    s,
                    c,
                    m["phase"],
                    at(m["start"]),
                    at(m["end"]),
                    q,
                    bars,
                    tr,
                    tight=tight,
                ):
                    out.append((obs.at, s, c, ep, seg, obs))
                    support[id(obs)] = entry_support(obs, q)
                for obs in historical(
                    index,
                    seg,
                    s,
                    c,
                    ep,
                    m["phase"],
                    at(m["start"]),
                    at(m["end"]),
                    q,
                    bars,
                    tr,
                    peers[ep],
                    tight,
                ):
                    out.append((obs.at, s, c, ep, seg, obs))
                    support[id(obs)] = entry_support(obs, q)
    groups = {}
    for _, s, c, ep, _, obs in sorted(out, key=lambda row: row[:5]):
        groups.setdefault((s, c, ep), []).append(obs)
    admitted = {id(x) for group in groups.values() for x in paired(group)}
    return {
        "execution_allowed": False,
        "counts": counts,
        "tight": tight,
        "observations": [
            dict(
                segment=seg,
                symbol=s,
                contract=c,
                epoch=ep,
                paired=id(o) in admitted,
                entry_status=support[id(o)][0],
                receipt=support[id(o)][1],
                **asdict(o)
            )
            for _, s, c, ep, seg, o in sorted(out, key=lambda row: row[:5])
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("decisions", type=Path)
    parser.add_argument("--tight", action="store_true")
    args = parser.parse_args()
    print(json.dumps(replay(args.directory, args.decisions, args.tight), indent=2))


if __name__ == "__main__":
    main()
