"""P01 observer subprocess. Cached, symbol-only float research, never selection."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic_ns
import argparse
import json
import os
import re
import sys

from src.strategies.ross_momentum.observation_float import _bounds, provider_pair_state


def _now():
    return datetime.now(timezone.utc)


def _fetch(provider, name, symbol):
    start = _now()
    started_ns = monotonic_ns()
    try:
        method = provider.provider_yahoo if name == "YAHOO" else provider.provider_finviz
        shares, status = method(symbol)
    except Exception as exc:
        shares, status = None, type(exc).__name__
    elapsed_ms = (monotonic_ns() - started_ns) / 1_000_000
    if status != "OK" or type(shares) is not int or not 0 < shares < 10**13:
        shares = None
        if not isinstance(status, str) or not status or status == "OK":
            status = "INVALID_RESULT"
    return dict(provider=name, requested_utc=start.isoformat(), received_utc=_now().isoformat(),
                shares=shares, status=status, scope="SYMBOL_ONLY", provider_elapsed_ms=elapsed_ms)


def _captured(row, symbol, cid, now):
    try:
        start, end = (datetime.fromisoformat(row[k]) for k in ("requested_utc", "received_utc"))
        return bool(not row.get("cached") and _bounds(row, symbol, cid) and start <= end <= now
                    and (now-start).total_seconds() <= 30)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _review(symbol, cid, receipts, provider, persistent=False):
    by_name = defaultdict(list)
    for r in receipts:
        if (isinstance(r, dict) and r.get("symbol") == symbol and type(r.get("con_id")) is int
                and r["con_id"] == cid and r.get("provider") in ("STOCKANALYSIS", "FINVIZ", "YAHOO")
                and r not in by_name[r["provider"]]):
            by_name[r["provider"]].append(r)
    result = dict(symbol=symbol, con_id=cid, execution_allowed=False, state="UNAVAILABLE",
                  attempted_by_observer=sorted(by_name), observations=[], captured_shares={})
    if any(len(group) > 1 for group in by_name.values()):
        return dict(result, state="AMBIGUOUS_RECEIPTS")
    # A captured failure also counts as an attempt. Never retry a rate limit
    # through a second client or reuse the provider's stale fallback cache.
    if provider is not None:
        from .observer_float_cache import lookup
        for name in ("YAHOO", "FINVIZ"):
            if name in by_name:
                continue
            observation = (lookup(name, symbol, cid, lambda: _fetch(provider, name, symbol))
                           if persistent else _fetch(provider, name, symbol))
            if observation.get("cached"):
                # The original measurement belongs to the initial acquisition.
                observation = dict(observation)
                observation.pop("provider_elapsed_ms", None)
            result["observations"].append(observation)
        key = os.environ.get("ROSS_FMP_API_KEY", "").strip()
        if (persistent and key and not any(o.get("shares") for o in result["observations"])
                and "YAHOO" not in by_name):
            from .observation_float import _fmp_float
            result["observations"].append(lookup("FMP", symbol, cid, lambda: _fmp_float(symbol, cid, key)))
    now = _now()
    valid = [group[0] for group in by_name.values() if _captured(group[0], symbol, cid, now)]
    result["captured_shares"] = {r["provider"]: r["shares"] for r in valid}
    values = list(result["captured_shares"].values())
    result["cached_shares"] = {r["provider"]: r["shares"]
        for r in [*(group[0] for group in by_name.values()), *result["observations"]]
        if r.get("cached") and r.get("shares")}
    for observation in result["observations"]:
        if observation.get("cached") or not observation.get("shares"):
            continue
        started = datetime.fromisoformat(observation["requested_utc"])
        if observation["shares"] and 0 <= (now-started).total_seconds() <= 30:
            values.append(observation["shares"])
    if not values:
        return result
    if len(values) == 1:
        return dict(result, state="SINGLE_SOURCE")
    lo, hi = min(values), max(values)
    if hi * 100 > lo * 102 or lo <= 20_000_000 < hi:
        return dict(result, state="CONFLICT")
    if len(valid) != len(values):
        for row in valid:
            low, high = _bounds(row, symbol, cid)
            if (low <= 20_000_000 < high or high * 100 > lo * 102 or hi * 100 > low * 102):
                return dict(result, state="PRECISION_UNCERTAIN")
    for a, b in combinations(valid, 2):
        state = provider_pair_state(a, b, symbol, cid)
        if state != "AGREE_REVIEW_ONLY":
            return dict(result, state=state)
    # Canonical provider methods return integers, not the original display
    # precision or a page digest. Never label that as verified corroboration.
    return dict(result, state="AGREE_REVIEW_ONLY" if len(valid) == len(values)
                else "NOMINAL_MATCH_ONLY")


def collect(candidates, *, network_allowed=True, persistent=False):
    """One result per distinct identity. All external calls require explicit True."""
    grouped, symbols, contracts = defaultdict(list), defaultdict(set), defaultdict(set)
    for c in candidates:
        if not isinstance(c, dict):
            continue
        symbol, cid = c.get("symbol"), c.get("con_id")
        if (not isinstance(symbol, str) or not re.fullmatch("[A-Z][A-Z0-9]{0,8}", symbol)
                or type(cid) is not int or cid <= 0):
            continue
        symbols[symbol].add(cid)
        contracts[cid].add(symbol)
        rows = c.get("float_receipts")
        grouped[symbol, cid].extend(rows if isinstance(rows, list) else [])

    def run(provider):
        def one(key):
            symbol, cid = key
            if len(symbols[symbol]) > 1 or len(contracts[cid]) > 1:
                return dict(symbol=symbol, con_id=cid, state="AMBIGUOUS_IDENTITY", execution_allowed=False)
            return _review(symbol, cid, grouped[key], provider, persistent)
        with ThreadPoolExecutor(max_workers=3) as pool:
            return list(pool.map(one, grouped))

    if network_allowed is not True or not grouped:
        return run(None)
    # FloatProvider.__init__ creates its tables. Isolate even these writes
    # from the scanner's canonical JSON and SQLite stores.
    from src.market_data.float_provider import FloatProvider
    with TemporaryDirectory(prefix="ross-float-") as root:
        provider = FloatProvider(cache_path=Path(root)/"float.json", sqlite_path=str(Path(root)/"float.db"))
        return run(provider)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    data = json.load(sys.stdin)
    if not isinstance(data, list):
        parser.error("expected a JSON list")
    with open(os.devnull, "w") as sink, redirect_stdout(sink):
        results = collect(data, network_allowed=not args.offline, persistent=not args.offline)
    print(json.dumps(results, allow_nan=False))


if __name__ == "__main__":
    main()
