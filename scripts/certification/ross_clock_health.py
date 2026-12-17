"""Ross P01 passive clock diagnostic. No IBKR access, clock changes or order authority.

Windows: python -I ross_clock_health.py [--once]
Compare UTC readings to V2 captures. A good offset is not a Windows sync
attestation. Never correct a retained market timestamp using a later reading.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import time
import uuid

SERVERS = ("time.windows.com", "time.google.com")
PERIOD = 300
# Diagnostic limits in milliseconds. These do not modify quote freshness.
WARN, HIGH, DISAGREEMENT, JUMP = 100, 250, 50, 100
SAMPLE = re.compile(r"^\s*\d{1,2}:\d{2}:\d{2}(?:\s*[AP]M)?,\s*([+-]\d{1,8}[.,]\d{1,9})s\s*$", re.I)


def offsets(output):
    """Only accept three complete numeric readings. Ignore localized headers."""
    values = []
    for line in output.splitlines():
        match = SAMPLE.fullmatch(line)
        if match:
            values.append(round(float(match[1].replace(",", ".")) * 1000, 4))
    return values if len(values) == 3 else []


def probe(server):
    if server not in SERVERS:
        raise ValueError("Unexpected time source")
    try:
        proc = subprocess.run(
            [r"C:\Windows\System32\w32tm.exe", "/stripchart", "/computer:" + server,
             "/dataonly", "/samples:3", "/period:2"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=18, check=False)
        if proc.returncode:
            return [], "COMMAND_FAILED"
        data = offsets(proc.stdout.decode("ascii", errors="replace"))
        return data, "OK" if data else "INCOMPLETE_OR_UNRECOGNIZED"
    except subprocess.TimeoutExpired:
        return [], "TIMEOUT"
    except OSError:
        return [], "UNAVAILABLE"


def classify(samples, jump_ms):
    if not math.isfinite(jump_ms) or abs(jump_ms) >= JUMP:
        return "CLOCK_JUMP"
    groups = [samples.get(server, []) for server in SERVERS]
    if any(len(group) != 3 or any(type(x) not in (int, float) or not math.isfinite(x)
                                  for x in group) for group in groups):
        return "UNKNOWN"
    a, b = map(median, groups)
    if abs(a - b) > DISAGREEMENT or any(max(g) - min(g) > DISAGREEMENT for g in groups):
        return "UNSTABLE"
    worst = max(abs(x) for g in groups for x in g)
    if worst >= HIGH:
        return "HIGH_OFFSET"
    return "CHECK_OFFSET" if worst >= WARN else "LOW_OFFSET"


def measure(previous=None, reader=probe):
    start, mono = time.time(), time.monotonic()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = dict(zip(SERVERS, pool.map(reader, SERVERS)))
    end, elapsed = time.time(), time.monotonic()
    samples = {s: pair[0] for s, pair in results.items()}
    changes = [(end - start) - (elapsed - mono)]
    if previous:
        changes.append((start - previous[0]) - (mono - previous[1]))
    jump = round(max(changes, key=abs) * 1000, 3)
    record = dict(schema="ROSS_CLOCK_V1", started_utc=datetime.fromtimestamp(start, timezone.utc).isoformat(),
                  ended_utc=datetime.fromtimestamp(end, timezone.utc).isoformat(),
                  status=classify(samples, jump), wall_minus_monotonic_ms=jump,
                  sample_gap_seconds=round(elapsed - previous[1], 2) if previous else None,
                  offsets_ms=samples, median_ms={s: median(x) if x else None for s, x in samples.items()},
                  source_status={s: pair[1] for s, pair in results.items()})
    return record, (end, elapsed)


def save(folder, record):
    day = record["ended_utc"][:10].replace("-", "")
    path = folder / (day + "_ROSS_CLOCK_UTC.jsonl")
    with path.open("a", encoding="utf-8") as out:
        out.write(json.dumps(record, sort_keys=True, allow_nan=False) + "\n")
        out.flush()
        os.fsync(out.fileno())
    return path


def next_delay(epoch):
    # All V2 observation starts are multiples of five minutes.
    delay = (-30 - epoch) % PERIOD
    return delay if delay >= 30 else delay + PERIOD


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if os.name != "nt" or Path.home().drive.upper() != "C:":
        raise SystemExit("Use the Windows laptop with its C: user profile.")
    import msvcrt
    folder = Path.home() / "RossObservationEvidence" / "P01_Clock"
    folder.mkdir(parents=True, exist_ok=True)
    if any(p.is_symlink() or p.is_junction() for p in (folder, folder.parent)):
        raise SystemExit("Unexpected output path.")
    run = uuid.uuid4().hex
    source = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    with (folder / "monitor.lock").open("a+b") as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise SystemExit("Clock monitor already active or lock unavailable.")
        previous = None
        print("Ross clock monitor. No TWS access. Ctrl+C stops this monitor only.", flush=True)
        while True:
            result, previous = measure(previous)
            result.update(run=run, sha256=source)
            path = save(folder, result)
            print(result["ended_utc"], result["status"], result["median_ms"], "ms", path, flush=True)
            if result["status"] != "LOW_OFFSET":
                print("Check clock evidence. Do not rely on this interval for timing decisions.", flush=True)
            if args.once:
                return
            time.sleep(next_delay(time.time()))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Clock monitor stopped.")
