"""Observer post-processing only. No broker, orders, account or runtime risk authority."""
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.three_engine_replay import (
    ActiveTrading, ExitFill, ExitReceipt, Plan, Selection, SetupMonitor, Snapshot,
)

UTC = timezone.utc


def stamp(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() is None:
        raise ValueError("naive clock")
    return t.astimezone(UTC)


def chart(records, at, cutoff=None):
    """Never use unfinished bars, incomplete responses or fill a gap synthetically."""
    frames = {}
    for kind, name, seconds in (("minute", "1m", 60), ("ten_second", "10s", 10)):
        rec = records[kind]
        start, end = stamp(rec["requested_utc"]), stamp(rec["ended_utc"])
        if rec["state"] != "COMPLETE" or not start <= end <= at:
            raise ValueError("history unavailable at decision")
        bars = {}
        for row in rec["items"]:
            t = int(row["date"])
            if t + seconds > start.timestamp():
                continue
            if t % seconds or t in bars or not start <= stamp(row["received_utc"]) <= end:
                raise ValueError("ambiguous history")
            bars[t] = Candle(*row["ohlc"], float(row["volume"]), datetime.fromtimestamp(t, UTC))
        cursor = int((cutoff or at).timestamp()) // seconds * seconds - seconds
        tail = []
        while cursor in bars:
            tail.append(bars[cursor])
            cursor -= seconds
        if not tail:
            raise ValueError("no synchronized closed bars")
        frames[name] = tail[::-1]
    five = []
    for bar in frames["1m"]:
        t = int(bar.timestamp.timestamp())
        if t % 300 == 0 and t + 300 <= (cutoff or at).timestamp():
            # The one-minute suffix is contiguous and ends at the current boundary.
            five.append([])
        if five and len(five[-1]) < 5:
            five[-1].append(bar)
    frames["5m"] = [Candle(g[0].open, max(b.high for b in g), min(b.low for b in g),
                           g[-1].close, sum(b.volume for b in g), g[0].timestamp)
                    for g in five if len(g) == 5]
    return frames


def review(stock, records, at, ask=None, facts=None, replay_bars=None, quote=None):
    if any((r["symbol"], r["con_id"]) != (stock.symbol, stock.con_id) for r in records.values()):
        raise ValueError("contract mismatch")
    frames = replay_bars or chart(records, at)
    ny = at.astimezone(ZoneInfo("America/New_York"))
    minute = ny.hour * 60 + ny.minute
    phase = ("PRE" if minute < 570 else "RTH_OPEN" if minute < 630 else
             "RTH_MID" if minute < 870 else "RTH_LATE")
    selection = Selection()
    if facts is None:
        selection.pin(stock.symbol, lambda _: [stock], stock.con_id)
    else:
        selection.refresh([stock])
        selection.risk_facts[stock] = facts
    monitor = SetupMonitor.from_history(selection, lambda *_: (stock, phase, at, frames))
    # Run only in the isolated, single-threaded replay process. A later
    # retrospective chart must never seed an earlier decision's ORB cache.
    from src.strategies.common.patterns import pattern_orb
    saved = pattern_orb._ORB_RANGE_LOCK
    try:
        pattern_orb._ORB_RANGE_LOCK = {}
        observation = monitor.recognize(stock, at, quote)
    finally:
        pattern_orb._ORB_RANGE_LOCK = saved
    if not observation:
        raise ValueError("registry input rejected")
    rows, plans = [], []
    epoch = int(at.timestamp())
    for r in observation[1]:
        rows.append(dict(id=r.setup_id, family=r.setup_family_id, detected=r.detected,
                         session_valid=r.session_valid, reason=r.rejection_reason,
                         flags=r.risk_flags, non_entry=r.non_entry_signal))
        if ask and r.detected and r.setup_family_id:
            plan = monitor.confirmed_family(stock, observation, (r.setup_family_id, epoch+10, ask, 1), epoch)
            if plan:
                plans.append(plan)
    context = observation[0].liquidity_context
    liquidity = dict(spread=context.spread, rvol=context.rvol, float_millions=context.float_millions)
    return dict(phase=phase, liquidity=liquidity, bars={k: len(v) for k, v in frames.items()}, patterns=rows), plans


def usable(row, direct=False):
    q = (row.get("direct_quote") if direct else None) or row.get("first_complete")
    if not q or row.get("broker_error") or row.get("feed_conflict") or q["market_data_type"] != 1:
        return None
    if any(q[k] != row[k] for k in ("symbol", "con_id", "request_id")):
        return None
    at = stamp(q["frozen_utc"])
    tick = int(q["last_trade_epoch"])
    if not tick <= stamp(q["last_trade_epoch_received_utc"]).timestamp() <= at.timestamp() <= tick + 2:
        return None
    if any(not 0 <= (at-stamp(q[k+"_received_utc"])).total_seconds() <= 2 for k in ("ask","bid")):
        return None
    bid, ask = [Decimal(str(q[k])) * 100 for k in ("bid", "ask")]
    if not 1 < bid <= ask or any(x != int(x) for x in (bid, ask)):
        return None
    return at, int(bid), int(ask), dict(q, rank=row.get("rank"))


def simulate(stock, quotes, plan=None):
    """Separate one-share fixture per experiment. Prices in cents, no commissions."""
    at, _, ask, q = quotes[0]
    epoch = int(at.timestamp())
    selection = Selection()
    selection.refresh([stock])
    account = ActiveTrading(selection, ask, lambda *_: 1)
    account.frame_epoch = epoch
    direct = plan is None
    if direct:
        plan = Plan(stock, "observer-manual", frozenset(), epoch, epoch+10, ask,
                    max(1, ask-max(1, ask//100)), ask, 1, family="MANUAL")
        key = account.buy_and_manage(plan, epoch, ask)
    else:
        account.start_trading(stock)
        key = account.confirm(plan, stock, epoch, ask, True, "observer-confirmed")
    if not key:
        return dict(state="ENTRY_BLOCKED")
    if not (account.fill(key, stock, "entry", 1, ask)
            and account.reconcile(key, stock, 1, 0, 1, verified=True)):
        raise ValueError("SIM protection failed")
    result = dict(state="OPEN_NO_OBSERVED_EXIT", family=plan.family, entry_id=q["request_id"],
                  entry_utc=at.isoformat(), ask_cents=ask, stop_cents=plan.stop, shares=1)
    for later, bid, _, sample in quotes[1:]:
        if later <= at or stamp(sample["bid_received_utc"]) <= at or int(sample["last_trade_epoch"]) <= at.timestamp():
            continue
        stopped = bid <= plan.stop
        if not stopped and (later-at).total_seconds() < 120:
            continue
        account.frame_epoch = int(later.timestamp())
        trade = account.trades[key]

        def receipt(status, revision):
            snap = Snapshot(stock, trade.owned, 0, 0, plan.stop, dict(trade.fills))
            return ExitReceipt(key, trade.exit_attempt, revision, snap, 0, 0, False, status, True)

        if stopped:
            applied = account.stop_fill(key, stock, "protective", 1, bid)
        else:
            applied = (account.request_exit(key, "TEST_TIMEOUT")
                       and account.settle_exit(key, receipt("CLEAR", 1)) == 1
                       and account.apply_exit_fill(ExitFill(key, stock, "timeout", 1, bid, 1)))
        if not applied:
            raise ValueError("SIM sell failed")
        account.settle_exit(key, receipt("FILLED", 2))
        if not trade.closed or trade.owned or account.available != bid:
            raise ValueError("SIM flat check failed")
        result.update(state="FLAT", exit_reason="SAMPLED_STOP" if stopped else "TEST_TIMEOUT",
                      exit_utc=later.isoformat(), exit_id=sample["request_id"], bid_cents=bid,
                      gross_cents=bid-ask)
        break
    return result


def experiments(quotes, context, evidence, previous_day, pins=()):
    """Emit independent tests plus the explicitly conditional shadow chain."""
    contracts = {}
    for r in [*context, *quotes]:
        contracts.setdefault((r["symbol"], r["con_id"]), ([], []))
    for r in context:
        if r["kind"] in ("minute", "ten_second") and r["state"] == "COMPLETE":
            contracts[r["symbol"], r["con_id"]][0].append(r)
    for row in quotes:
        contracts[row["symbol"], row["con_id"]][1].append(row)
    facts = {(e["symbol"], e["con_id"], e["request_id"]): e for e in evidence}
    for (symbol, cid), (history, samples) in contracts.items():
        stock = CandidateIdentity(symbol, con_id=cid, currency="USD")
        base = dict(symbol=symbol, con_id=cid, manual_symbol=symbol in pins,
                    execution_allowed=False, risk_service="FIXED_ONE_SHARE_FIXTURE")
        good, direct = [], []
        for row in samples:
            try:
                first = usable(row, direct=True)
                if first:
                    direct.append(first)
                value = usable(row)
                if value:
                    good.append(value)
            except (ValueError, KeyError, TypeError, ArithmeticError):
                continue
        good.sort(key=lambda x: x[0])
        direct.sort(key=lambda x: x[0])
        if not (history or symbol in pins or any(type(x.get("rank")) is int and 1 <= x["rank"] <= 5 for x in samples)):
            continue
        try:
            yield dict(base, lane="E3_DIRECT_SIM", **(simulate(stock, direct) if direct else
                                                      dict(state="NO_FRESH_CENT_QUOTE")))
        except Exception as exc:
            yield dict(base, lane="E3_DIRECT_SIM", state="ERROR", issue=type(exc).__name__)
        pairs = []
        for fast in (r for r in history if r["kind"] == "ten_second"):
            slow = [r for r in history if r["kind"] == "minute"
                    and stamp(r["requested_utc"]) <= stamp(fast["requested_utc"])]
            if slow:
                pairs.append(dict(minute=max(slow, key=lambda r: r["requested_utc"]), ten_second=fast))
        if not pairs:
            yield dict(base, lane="E2_SYMBOL", state="NO_COMPLETE_HISTORY_PAIR")
        for pair in pairs:
            at = max(stamp(r["ended_utc"]) for r in pair.values())
            audit = dict(base, lane="E2_SYMBOL", decision_utc=at.isoformat(),
                         history_ids=[r["request_id"] for r in pair.values()])
            try:
                report, _ = review(stock, pair, at)
                yield dict(audit, state="EVALUATED", **report)
            except Exception as exc:
                yield dict(audit, state="HISTORY_OR_REGISTRY_BLOCK", issue=str(exc)[:140])
                # Retrospective pattern study only. Never feed it to sequential decisions.
                try:
                    anchor = min(stamp(r["requested_utc"]) for r in pair.values())
                    for r in pair.values():
                        if stamp(r["requested_utc"]) > stamp(r["ended_utc"]):
                            raise ValueError("invalid request time")
                    bars = chart(pair, at, cutoff=anchor)
                    report, _ = review(stock, pair, anchor, replay_bars=bars)
                    yield dict(audit, lane="E2_HISTORICAL_ONLY", state="EVALUATED",
                               chart_utc=anchor.isoformat(), **report)
                except Exception as error:
                    yield dict(audit, lane="E2_HISTORICAL_ONLY", state="BLOCKED", issue=str(error)[:140])
        if not good:
            yield dict(base, lane="E1_E2_E3_SHADOW", state="NO_FRESH_COMPLETE_QUOTE")
        seen = set()
        for i, (at, bid, ask, q) in enumerate(good):
            audit = dict(base, lane="E1_E2_E3_SHADOW", decision_utc=at.isoformat(),
                         request_id=q["request_id"])
            e = facts.get((symbol, cid, q["request_id"]), {})
            try:
                if type(q["rank"]) is not int or not 1 <= q["rank"] <= 50:
                    yield dict(audit, state="OUTSIDE_SCANNER")
                    continue
                if (e.get("review_ready") is not True or e.get("quote_valid") is not True
                        or e.get("frozen_utc") != q["frozen_utc"]
                        or e.get("volume_status") != "TWS_CALIBRATED"
                        or e.get("float_status") != "CORROBORATED"
                        or e.get("catalyst", {}).get("status") != "ISSUER_EVENT"
                        or e.get("rvol_status") != "VERIFIED"):
                    yield dict(audit, state="SELECTION_EVIDENCE_MISSING")
                    continue
                close, = [b["ohlc"][3] for r in context if r["kind"] == "daily"
                          and r["request_id"] == e["receipt_ids"]["daily"]
                          and (r["symbol"], r["con_id"]) == (symbol,cid)
                          and r["state"] == "COMPLETE" and stamp(r["ended_utc"]) <= at
                          for b in r["items"] if b["date"] == previous_day]
                gain = (Decimal(str(q["last"])) / Decimal(str(close))-1)*100
                ny = at.astimezone(ZoneInfo("America/New_York"))
                minimum = 100000 if ny.hour*60+ny.minute < 570 else 1000000
                audit.update(gain_pct=float(gain), volume=e["volume"], rvol=e["rvol_20d"],
                             float_shares=e["float_shares"])
                if not (1 <= q["last"] <= 20 and gain >= 10 and e["volume"] >= minimum
                        and e["rvol_20d"] >= 5 and 0 < e["float_shares"] <= 20000000):
                    yield dict(audit, state="SELECTION_THRESHOLDS")
                    continue
                ready = [p for p in pairs if all(stamp(r["ended_utc"]) <= at for r in p.values())]
                if not ready:
                    yield dict(audit, state="NO_PRIOR_HISTORY")
                    continue
                pair = max(ready, key=lambda p: stamp(p["ten_second"]["requested_utc"]))
                audit["history_ids"] = [r["request_id"] for r in pair.values()]
                report, plans = review(stock, pair, at, ask,
                                       (float(gain), e["rvol_20d"], e["float_shares"]/1e6), quote=q)
                yield dict(audit, state="CONFIRMED" if plans else "NO_CONFIRMED_TRIGGER", **report)
                for plan in plans:
                    if plan.key not in seen:
                        seen.add(plan.key)
                        yield dict(audit, lane="SEQUENTIAL_SIM", **simulate(stock, good[i:], plan))
            except Exception as exc:
                yield dict(audit, state="BLOCKED", issue=str(exc)[:140])
