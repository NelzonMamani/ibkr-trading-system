"""Read-only ABCD price-edge audit over chronological MDC focus journals.

Run python -m tools.ross.audit_abcd_lifecycle archive1.zip archive2.zip ...
The scope is traded 10s resets. No setup or order is created by this report.
"""
import json
from datetime import timedelta
from decimal import Decimal
from zipfile import ZipFile

from src.strategies.ross_momentum.observation_replay import stamp
from src.strategies.ross_momentum.observation_stream import ClosedTradeStream


def audit_lifecycle(journal):
    """Rebuild from raw pairs. Never use a later candle to explain an earlier signal."""
    streams, bars, prior, seen, retired = {}, {}, {}, {}, set()
    output = []
    for row in journal:
        kind = row["kind"]
        if kind not in ("TRADES_5S", "CHART_REVIEW", "IB_ERROR", "CANCEL"):
            continue
        if row.get("execution_allowed") is not False:
            raise ValueError("expected read-only evidence")
        key = row["symbol"], row["con_id"], row["request_id"], row["connection_epoch"]
        if kind in ("IB_ERROR", "CANCEL"):
            retired.add(key)
            continue
        if kind == "TRADES_5S":
            if key in retired:
                continue
            if key not in streams:
                streams[key] = ClosedTradeStream(*key)
                bars[key] = {}
            try:
                pair = streams[key].push(*key[2:], int(row["start"]), *map(float, row["ohlc"]),
                                         Decimal(row["volume"]), row["received_utc"])
            except (KeyError, ValueError, TypeError, ArithmeticError, OverflowError):
                retired.add(key)
                continue
            if pair:
                bars[key][stamp(pair["bar_close_utc"])] = pair
            continue
        for event in row["triggers"]:
            if event["family"] != "ABCD" or event["timeframe"] != "10s":
                continue
            end = stamp(event["bar_close_utc"])
            decision, finish = stamp(row["decision_utc"]), stamp(row["finished_utc"])
            level, stop = event["trigger_cents"], event["stop_cents"]
            ident = event["event_id"]
            if (not end <= decision <= finish < end + timedelta(seconds=10)
                    or end.timestamp() % 10 or end != stamp(row["bar_close_utc"])
                    or ident != f"{key[1]}:ABCD:10s:{int(end.timestamp())}"
                    or any(type(v) is not int for v in (level, stop)) or not 0 < stop < level):
                raise ValueError("invalid ABCD identity, timing or levels")
            signature = (key, level, stop, row["risk_off"])
            if ident in seen:
                if seen[ident] != signature:
                    raise ValueError("conflicting ABCD occurrence")
                continue
            seen[ident] = signature
            result = dict(event_id=ident, symbol=key[0], close_utc=end.isoformat(),
                          trigger_cents=level, stop_cents=stop, execution_allowed=False)
            output.append(result)
            candles = bars.get(key, {})
            previous = candles.get(end - timedelta(seconds=10))
            current = candles.get(end)
            if key in retired or row["risk_off"]:
                result.update(state="RETIRED_OR_VETOED")
                continue
            if not previous or not current or stamp(current["received_utc"]) > decision:
                result.update(state="NO_CONTIGUOUS_TRADED_PAIR")
                continue
            before, after = (Decimal(str(b["ohlc"][3])) for b in (previous, current))
            result.update(before=str(before), after=str(after), volume=current["volume"])
            if not before*100 <= level < after*100:
                result.update(state="NO_FRESH_CROSS")
                continue
            # Only an earlier observation on this subscription and price can
            # define a repeat. A new stop does not erase the prior occurrence.
            last = prior.get((key, level))
            prior[key, level] = end
            if last is None:
                result.update(state="FIRST_OBSERVED_CROSS")
                continue
            if last >= end:
                raise ValueError("out-of-order ABCD review")
            result.update(seconds_since_prior=int((end-last).total_seconds()))
            between = sorted(t for t in candles if last < t < end)
            if len(between) != (end-last).total_seconds() / 10 - 1:
                result.update(state="RESET_PATH_INCOMPLETE")
                continue
            reset = next(t for t in between if Decimal(str(candles[t]["ohlc"][3]))*100 <= level)
            result.update(state="TRADED_RECROSS", reset_utc=reset.isoformat(),
                          reset_close=str(candles[reset]["ohlc"][3]))
    return output


def read_journal(paths):
    scope = boundary = None
    for path in paths:
        with ZipFile(path) as z:
            if len(z.namelist()) != len(set(z.namelist())):
                raise ValueError("ambiguous archive")
            meta = json.loads(z.read("metadata.json"))
            identity = tuple(meta[k] for k in ("run", "ny_date", "connection_epoch", "source_sha256"))
            start, end = stamp(meta["window_start"]), stamp(meta["window_end"])
            if (meta["execution_allowed"] is not False or end-start != timedelta(minutes=15)
                    or (scope is not None and (identity != scope or start != boundary))):
                raise ValueError("need consecutive windows on the same connection")
            scope, boundary = identity, end
            for row in map(json.loads, z.open("focus_bars.jsonl")):
                if row["connection_epoch"] != meta["connection_epoch"]:
                    raise ValueError("wrong connection")
                yield row


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", nargs="+")
    print(json.dumps(audit_lifecycle(read_journal(parser.parse_args().archives)), indent=2))
