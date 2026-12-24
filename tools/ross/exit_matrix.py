"""Compare the existing supervised shadow policies on continuously observed bids."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal

from tools.ross.protection_study import experiments
from tools.ross.setup_exits import bid_grid


def evaluate(books, index, stop, trigger):
    """Reuse PAPER's policy implementations. No order events or inferred fills."""
    t, bid, ask, stream = books[index][:4]
    if not 0 < stop < bid <= ask:
        raise ValueError("invalid entry")
    start = datetime.fromtimestamp(t, timezone.utc)
    ask, stop = Decimal(str(ask)), Decimal(str(stop))
    trigger = Decimal(str(trigger)) if trigger is not None and stop < trigger <= ask else None
    path = []
    last = t
    interrupted = False
    for j in range(index + 1, len(books)):
        now, price, _, source = books[j][:4]
        if source != stream or now - last > 2 or now < last:
            interrupted = True
            break
        if now == last:
            continue
        when = datetime.fromtimestamp(now, timezone.utc)
        if when <= start:
            continue
        path.append((when, Decimal(str(price))))
        last = now
        if now - t >= 120 or price <= stop:
            break
    result = {}
    for horizon in (30, 60, 120):
        policies = bid_grid(start, ask, stop, path, horizon)
        policies.update(experiments(start, ask, stop, trigger, path, horizon))
        marks = {}
        for name, item in policies.items():
            state = item["state"]
            gross = None
            if name == "FAILED_BREAK" and trigger is None:
                state = "NO_CONFIRMED_BREAK"
            elif state == "OBSERVED":
                gross = item["gross_cents"]
                if item["reason"] == "TARGET":
                    gross = min(gross, float((ask-stop)*(3 if name == "FIXED_3R" else 2)))
            elif state == "INCOMPLETE" and interrupted:
                state = "INTERRUPTED"
            marks[name] = (state, gross)
        result[str(horizon)] = marks
    return result


def compare(rows):
    from tools.ross.experiment_suite import stats
    grouped = defaultdict(list)
    for r in rows:
        if r.get("execution_allowed") is not False:
            raise ValueError("expected research rows")
        for family, grid in r.get("exit_matrix", {}).items():
            for horizon, policies in grid.items():
                for name, (state, value) in policies.items():
                    grouped[family, horizon, name].append(
                        (r["symbol"], policies["FIXED_2R"][1], value, state))
    result = {}
    for (family,horizon,name), cases in grouped.items():
        pairs = [(s,a,b) for s,a,b,_ in cases if None not in (a,b)]
        result.setdefault(family,{}).setdefault(horizon,{})[name] = dict(
            states=Counter(r[3] for r in cases),
            fixed=stats([(s,a) for s,a,b in pairs]),
            alternative=stats([(s,b) for s,a,b in pairs]),
            matched=len(pairs), better=sum(b>a for s,a,b in pairs),
            worse=sum(b<a for s,a,b in pairs))
    return result


def matched_horizons(rows):
    """Compare timeouts only on the same observed cases at all three horizons."""
    from tools.ross.experiment_suite import stats
    grouped = defaultdict(list)
    for row in rows:
        for family, grid in row.get("exit_matrix", {}).items():
            for policy in grid["30"]:
                values = [grid[str(h)][policy][1] for h in (30, 60, 120)]
                grouped[family, policy].append((row["symbol"], values))
    report = {}
    for (family, policy), group in grouped.items():
        pairs = [(s, v) for s, v in group if None not in v]
        marks = {str(h): stats([(s, v[i]) for s,v in pairs])
                 for i,h in enumerate((30,60,120))}
        delta = Counter()
        for symbol, values in pairs:
            delta[symbol] += values[2] - values[0]
        report.setdefault(family, {})[policy] = dict(
            eligible=len(group), paired=len(pairs), horizons=marks,
            change_120_vs_30=sum(delta.values()) if pairs else None,
            change_without_best_symbol=sum(delta.values())-max(delta.values()) if len(delta)>1 else None)
    return report
