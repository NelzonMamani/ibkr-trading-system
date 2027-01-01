"""Run one chronological comparison on local bars, with optional trial ledger."""
import argparse
import csv
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path

from .forecast import PositiveForecast, fit
from .momentum_study import Bar, Study, Rule, choose


def read_sample(stream, minutes):
    bars, sizes = [], {}
    starts = {}
    for row in csv.DictReader(stream):
        day = date.fromisoformat(row["day"])
        size = int(row["session_slots"])
        if size != sizes.setdefault(day, size) or not 0 < size <= 390 // minutes:
            raise ValueError("inconsistent session length")
        key = row["symbol"].strip()
        cutoff = row.get("valid_from") or ""
        if starts.setdefault(key, cutoff) != cutoff:
            raise ValueError("inconsistent as-traded price boundary")
        if cutoff and day < date.fromisoformat(cutoff):
            continue
        bars.append(Bar(day, key, int(row["slot"]),
                        *(float(row[k]) for k in ("opening", "high", "low", "close")),
                        int(row["volume"])))
    present = {b.day for b in bars}
    return Study(bars, minutes, {d: sizes[d] for d in present})


def metrics(result):
    priced = sum(t.net is not None for t in result.tickets)
    return dict(wins=result.wins, priced=priced, pending=len(result.tickets) - priced,
                win_pct=round(100 * result.wins / priced, 4) if priced else None,
                net_usd=result.net / 10000 if result.complete else None,
                reserved_usd=(200000 - result.cash_left) / 100)


def evaluate(study, split, ledger=None):
    train = sorted(d for d in study.slots if d < split)
    test = sorted(d for d in study.slots if d >= split)
    if not train or not test:
        raise ValueError("supply dates on both sides of the test boundary")
    selected, trials = choose(study, train)
    if ledger is not None:
        with Path(ledger).open("x", encoding="utf8") as output:
            for rule, base, stress in trials:
                row = dict(rule=asdict(rule), selected=rule == selected,
                           standard=metrics(base), stress=metrics(stress))
                print(json.dumps(row, sort_keys=True), file=output)

    def test_rule(rule):
        if rule is None:
            return None
        return dict(rule=asdict(rule), standard=metrics(study.run(rule, test)),
                    stress=metrics(study.run(rule, test, 2)))

    forecast = PositiveForecast(fit(study, split), fit(study, split, 2))
    return dict(forecast=dict(standard=metrics(study.run(forecast, test)),
                              stress=metrics(study.run(forecast, test, 2))),
                train_days=len(train), test_days=len(test), trials=len(trials),
                first_test_day=test[0].isoformat(), baseline=test_rule(Rule()),
                entry=test_rule(Rule("range", "agreement", .65, "time")),
                blend=test_rule(Rule("any", "agreement", .65, "trail")),
                selected=test_rule(selected))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bars", type=Path)
    parser.add_argument("--minutes", type=int, choices=(5, 15), required=True)
    parser.add_argument("--test-from", type=date.fromisoformat, required=True)
    parser.add_argument("--ledger", type=Path)
    args = parser.parse_args()
    with args.bars.open(encoding="utf-8-sig", newline="") as stream:
        study = read_sample(stream, args.minutes)
    print(json.dumps(evaluate(study, args.test_from, args.ledger), indent=2))


if __name__ == "__main__":
    main()
