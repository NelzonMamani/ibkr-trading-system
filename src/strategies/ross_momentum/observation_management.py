"""Isolated one-share P01 experiments. No broker or runtime order authority."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from src.strategies.ross_momentum.three_engine_replay import (
    ActiveTrading, ExitFill, ExitReceipt, Plan, Selection, Snapshot,
)


def minute_macd(bars, at):
    """Closed contiguous 1m context from frames_at. Separate zero and signal crosses."""
    from .patterns.pattern_inputs import _macd

    out = dict(timeframe="1m", parameters=[12, 26, 9], execution_allowed=False,
               status="UNAVAILABLE")
    if not isinstance(at, datetime) or at.utcoffset() is None:
        return out
    end = at.astimezone(timezone.utc).replace(second=0, microsecond=0)
    values = []
    for bar in reversed(bars):
        when = bar.timestamp
        if (not isinstance(when, datetime) or when.utcoffset() is None
                or when != end - timedelta(minutes=len(values) + 1)
                or type(bar.close) not in (int, float) or not 0 < bar.close < 10**10
                or type(bar.volume) not in (int, float) or not 0 < bar.volume < 10**15):
            break
        values.append(float(bar.close))
    out.update(consecutive_bars=len(values))
    if len(values) < 34:
        return out
    values.reverse()
    line, signal, histogram = _macd(values)
    previous = _macd(values[:-1]) if len(values) >= 35 else None
    cross = None
    if previous is not None:
        cross = ("BEARISH" if previous[0] >= previous[1] and line < signal else
                 "BULLISH" if previous[0] <= previous[1] and line > signal else "NONE")
    return dict(out, status="MEASURED", last_close_utc=end.isoformat(),
                line=line, signal=signal, histogram=histogram,
                above_zero=line > 0, above_signal=line > signal, signal_cross=cross)


def _progress(checks, result, seconds, bid):
    """Update only after quote validation. A later bid cannot backfill an earlier price."""
    ask, risk = result["ask_cents"], result["initial_risk_cents"]
    for limit in (30, 60):
        row = checks[str(limit)]
        if row["status"] != "CENSORED":
            continue
        if seconds <= limit:
            row.update(last_s=seconds, last_bid_cents=bid, last_r=(bid-ask)/risk)
            row["peak_bid_cents"] = max(bid, row.get("peak_bid_cents", bid))
            if bid > ask:
                row.setdefault("first_favourable_s", seconds)
        if seconds >= limit:
            gap = (result["missing_observation_seconds"] or result["reconnect_count"]
                   or result["resubscription_count"] or limit - row.get("last_s", 0) > 1)
            row["status"] = "GAPPED" if gap else "MEASURED"


def _subscription(sample):
    """Normalize the SDK integer and its canonical seconds.csv spelling."""
    if "stream_id" not in sample:
        return None
    raw = sample["stream_id"]
    if (type(raw) not in (int, str) or not str(raw).isascii()
            or not str(raw).isdigit() or not 1 <= len(str(raw)) <= 10
            or str(raw).startswith("0") or int(raw) > 2**31-1):
        raise ValueError("invalid stream ID")
    return int(raw), datetime.fromisoformat(sample["requested_utc"])


def _bound(stock, quote):
    """Check contract and receipt clock on normalized observer tuples."""
    try:
        at, bid, ask, sample = quote
        from src.market_data.ross_book_clock import book_rejection
        _subscription(sample)
        # A clean outer wrapper cannot clear a fault on the actual receipt.
        # Accept the CSV spelling of a false conflict alongside legacy tuples.
        if (sample.get("broker_error") or sample.get("feed_conflict") not in (None, "", False, "False")
                or ("market_data_type_received_utc" in sample and "market_data_type" not in sample)):
            return False
        if ("connection_epoch" in sample) != ("connection_start_utc" in sample):
            return False
        if "connection_epoch" in sample:
            epoch = sample["connection_epoch"]
            if type(epoch) is not int or epoch <= 0:
                return False
        if "market_data_type" in sample and (
                type(sample["market_data_type"]) is not int or sample["market_data_type"] != 1):
            return False
        if sample.get("book_source") == "TICK_BID_ASK":
            event = datetime.fromisoformat(sample["book_market_utc"])
            if (book_rejection(event, at, at)
                    or event > datetime.fromisoformat(sample["bid_received_utc"])
                    or sample["bid_received_utc"] != sample["ask_received_utc"]):
                return False
        start = None
        if "connection_start_utc" in sample:
            start = datetime.fromisoformat(sample["connection_start_utc"])
            if (start.utcoffset() is None or start > at
                    or int(sample["last_trade_epoch"]) < start.timestamp()):
                return False
        # A newly frozen quote may still contain callbacks from a retired
        # subscription. Legacy tuples lack a request clock, so retain their
        # connection boundary where present.
        if "requested_utc" in sample:
            requested = datetime.fromisoformat(sample["requested_utc"])
            if requested > at or (start is not None and requested < start):
                return False
            start = requested
        for field in ("bid_received_utc", "ask_received_utc",
                      "last_trade_epoch_received_utc", "market_data_type_received_utc"):
            if field not in sample:
                continue
            received = datetime.fromisoformat(sample[field])
            if received > at or (start is not None and received < start):
                return False
            if field == "last_trade_epoch_received_utc" and received.timestamp() < int(sample["last_trade_epoch"]):
                return False
        return (
            (sample["symbol"], sample["con_id"]) == (stock.symbol, stock.con_id)
            and type(sample["con_id"]) is int
            and type(sample["request_id"]) is int and sample["request_id"] > 0
            and type(bid) is int and type(ask) is int and 1 < bid <= ask
            and (("bid" not in sample and "ask" not in sample)
                 or (Decimal(str(sample["bid"])) == Decimal(bid).scaleb(-2)
                     and Decimal(str(sample["ask"])) == Decimal(ask).scaleb(-2)))
            and at.utcoffset() is not None
            and datetime.fromisoformat(sample["frozen_utc"]) == at
            and type(sample["last_trade_epoch"]) in (int, str)
            and str(sample["last_trade_epoch"]).isascii()
            and str(sample["last_trade_epoch"]).isdecimal()
            and 0 <= at.timestamp() - int(sample["last_trade_epoch"]) <= 2
            and not book_rejection(sample.get("bid_received_utc"), sample.get("ask_received_utc"), at)
        )
    except (AttributeError, ArithmeticError, KeyError, TypeError, ValueError, OSError):
        return False


def _close(account, key, at, bid, reason):
    trade = account.trades[key]
    plan = trade.plan
    account.frame_epoch = int(at.timestamp())

    def receipt(status, revision):
        snap = Snapshot(plan.stock, trade.owned, 0, 0, plan.stop, dict(trade.fills))
        return ExitReceipt(key, trade.exit_attempt, revision, snap, 0, 0, False, status, True)

    # Only the original protective stop has a stop execution. A synthetic
    # trail or timeout must clear that protection before a managed sell.
    if reason == "SAMPLED_STOP":
        applied = account.stop_fill(key, plan.stock, "protective", 1, bid)
    else:
        applied = (account.request_exit(key, reason)
                   and account.settle_exit(key, receipt("CLEAR", 1)) == 1
                   and account.apply_exit_fill(ExitFill(key, plan.stock, reason, 1, bid, 1)))
    if not applied:
        raise ValueError("SIM sell failed")
    account.settle_exit(key, receipt("FILLED", 2))
    if not trade.closed or trade.owned or trade.covered or trade.pending:
        raise ValueError("SIM flat check failed")


def manage(stock, quotes, plan=None, *, abcd_closes=None):
    """Replay one immutable initial stop plus a software trail, using usable() quotes.

    One R is entry ask minus original stop in cents. After a bid reaches +1R,
    follow the highest sampled bid one R behind. Only a later bid may exit.
    No interpolation, commissions, order transport or shared buying power.
    """
    return _manage(stock, quotes, plan, abcd_closes, "TRAIL_1R")


def compare_exits(stock, quotes, plan=None, *, include_liquidity=False, pressure=None, include_3r=False,
                  direct_stop_cents=None):
    """Replay the same chronological one-share entry under three independent SIM policies.

    Optional SPREAD_2R tests an early exit on two consecutive independently
    refreshed wide books within two seconds, retaining FIXED_2R protection.
    These are research hypotheses, not estimated execution prices.

    FIXED_2R holds the initial stop. BREAKEVEN_2R raises it to the entry
    ask after +1R. Both take the first observed bid at or above +2R before
    timeout. TRAIL_1R retains the original uncapped software trail. All
    gross returns omit fees. A matched sample does not imply a broker fill.

    MFE and MAE are non-negative magnitudes in initial R for matched paths
    only. The bid at entry captures the spread. Each policy stops observing
    at its own exit. Missing time, reconnects and stream replacements disqualify the group.
    """
    if direct_stop_cents is not None and (plan is not None or type(direct_stop_cents) is not int
                                          or direct_stop_cents <= 0):
        raise ValueError("Only direct SIM may specify an independent stop")
    path = tuple(quotes)
    outcomes = {}
    modes = ("FIXED_2R", "BREAKEVEN_2R", "TRAIL_1R")
    if include_3r:
        modes += ("FIXED_3R",)
    if include_liquidity:
        modes += ("SPREAD_2R",)
    if pressure is not None:
        modes += ("PRESSURE_2R", "PRESSURE_TRAIL")
    for mode in modes:
        row = _manage(stock, path, plan, None, mode, explain=True, direct_stop_cents=direct_stop_cents,
                      pressure=pressure if mode.startswith("PRESSURE_") else None)
        if row["state"] == "FLAT":
            row["gross_r"] = row["gross_cents"] / row["initial_risk_cents"]
        outcomes[mode] = dict(row, execution_allowed=False)
    rows = outcomes.values()
    gaps = any(r.get("missing_observation_seconds") or r.get("reconnect_count")
               or r.get("resubscription_count") for r in rows)
    if any(r["state"] == "ENTRY_BLOCKED" for r in rows):
        state = "ENTRY_BLOCKED"
    elif any(r["state"] != "FLAT" for r in rows):
        state = "INCOMPLETE"
    else:
        state = "GAPPED" if gaps else "MATCHED"
    if state == "MATCHED":
        for row in rows:
            ask, risk = row["ask_cents"], row["initial_risk_cents"]
            row["observed_mfe_r"] = max(0, row["highest_bid_cents"] - ask) / risk
            row["observed_mae_r"] = max(0, ask - row["lowest_bid_cents"]) / risk
    return dict(state=state, execution_allowed=False, coverage_gap=gaps, outcomes=outcomes)


def _open_sim(stock, plan, epoch, ask, direct):
    selection = Selection()
    selection.refresh([stock])
    account = ActiveTrading(selection, plan.limit, lambda *_: 1)
    account.frame_epoch = epoch
    if direct:
        key = account.buy_and_manage(plan, epoch, ask)
    else:
        account.start_trading(stock)
        key = account.confirm(plan, stock, epoch, ask, True, "observer-confirmed")
    if not key:
        return None, None
    if not (account.fill(key, stock, "entry", 1, ask)
            and account.reconcile(key, stock, 1, 0, 1, verified=True)):
        raise ValueError("SIM protection failed")

    return account, key


def _manage(stock, quotes, plan, abcd_closes, mode, *, explain=False, candle_exit=None, pressure=None,
            direct_stop_cents=None):
    if not quotes or not _bound(stock, quotes[0]):
        return dict(state="ENTRY_BLOCKED")
    at, bid, ask, q = quotes[0]
    epoch = int(at.timestamp())
    direct = plan is None
    if direct:
        plan = Plan(stock, "observer-manual", frozenset(), epoch, epoch+10, ask,
                    direct_stop_cents if direct_stop_cents is not None else max(1, ask-max(1, ask//100)),
                    ask, 1, family="MANUAL")
    if (plan.stock != stock or plan.size != 1 or type(plan.limit) is not int
            or plan.limit < ask):
        return dict(state="ENTRY_BLOCKED")
    # Exits are valued at the bid. Do not open an experiment with a stop
    # already breached by the entry spread and then wait for a later bid.
    explanation = {}
    valid_stop = type(plan.stop) is int and 0 < plan.stop < ask
    if explain:
        explanation.update(entry_bid_cents=bid, ask_cents=ask, spread_cents=ask-bid,
                           candidate_utc=at.isoformat(), candidate_request_id=q["request_id"])
        if valid_stop:
            explanation.update(stop_cents=plan.stop, initial_risk_cents=ask-plan.stop,
                               bid_stop_buffer_cents=bid-plan.stop, spread_r=(ask-bid)/(ask-plan.stop))
    if not valid_stop or bid <= plan.stop:
        if explain:
            explanation["protection_reason"] = ("INVALID_STOP_PRICE" if not valid_stop else
                                                "BID_AT_STOP" if bid == plan.stop else "BID_BELOW_STOP")
        return dict(state="ENTRY_BLOCKED", issue="INVALID_ENTRY_PROTECTION", **explanation)
    account, key = _open_sim(stock, plan, epoch, ask, direct)
    if not key:
        return dict(state="ENTRY_BLOCKED")

    if abcd_closes is not None:
        from src.strategies.ross_momentum.strategy_policy import standalone_one_share_profit_basis
        order = dict(terminal=True, filled=1, requested=1,
                     request=dict(setup_family_id=plan.family, stop_loss_price=plan.stop / 100))
        basis = standalone_one_share_profit_basis(order, ask / 100)
        if plan.family != "ABCD" or not basis:
            raise ValueError("invalid comparison basis")
        target = Decimal(str(basis[2])) * 100
    risk = ask - plan.stop
    active = plan.stop
    events = [dict(kind="INITIAL", utc=at.isoformat(), request_id=q["request_id"],
                   stop_cents=active)]
    result = dict(state="OPEN_NO_OBSERVED_EXIT", family=plan.family, entry_id=q["request_id"],
                  entry_utc=at.isoformat(), ask_cents=ask, stop_cents=active, shares=1,
                  initial_risk_cents=risk, active_stop_cents=active, stop_events=events,
                  valid_observations=1, last_observed_utc=at.isoformat(),
                  missing_observation_seconds=0, max_observation_gap_s=0.0)
    result["progress_seconds"] = {s: dict(status="CENSORED") for s in ("30", "60")}
    if explain:
        result.update(explanation)
        result.update(lowest_bid_cents=bid, highest_bid_cents=bid)
    subscription = _subscription(q)
    connection = q.get("connection_epoch")
    connected_at = datetime.fromisoformat(q["connection_start_utc"]) if connection is not None else None
    result.update(reconnect_count=0, resubscription_count=0,
                  exit_after_reconnect=False, exit_on_reconnect=False,
                  entry_connection_epoch=connection, last_connection_epoch=connection)
    if abcd_closes is not None:
        result.update(target_cents=int(target), trigger_cents=plan.trigger, observed_bars=0)
        evaluated = set()
    if candle_exit is None and mode not in ("TRAIL_1R", "PRESSURE_TRAIL"):
        result["target_cents"] = ask + (3 if mode == "FIXED_3R" else 2) * risk
    wide_at = None
    if mode == "SPREAD_2R":
        # At least two ticks, twice entry spread and half the initial risk.
        result["wide_threshold_cents"] = max(2, 2 * (ask - bid), (risk + 1) // 2)
    previous = at
    timed = candle_exit is None and abcd_closes is None
    deadline = at + timedelta(seconds=120)
    if timed:
        result["timeout_due_utc"] = deadline.isoformat()

    def receipt_key(sample):
        return sample.get("connection_epoch"), sample["request_id"], sample.get("receipt_kind") == "direct"

    # Older archives lack some callback clocks. Once the price path supplies
    # them, a partial sample cannot downgrade that evidence on resubscription.
    provenance = {"market_data_type", "market_data_type_received_utc", "last_trade_epoch_received_utc"}
    required = provenance.intersection(q)
    seen = {receipt_key(q)}
    for quote in quotes[1:]:
        if not _bound(stock, quote):
            continue
        later, bid, offer, sample = quote
        request = sample["request_id"]
        current = sample.get("connection_epoch")
        bid_at = datetime.fromisoformat(sample["bid_received_utc"])
        # A delayed paired callback must not price a later timed exit.
        if sample.get("book_source") == "TICK_BID_ASK":
            bid_at = datetime.fromisoformat(sample["book_market_utc"])
        # V5 epochs use time_ns. Do not return to an old feed or mix untagged
        # legacy observations into a session with connection evidence.
        if ((connection is None) != (current is None)
                or (connection is not None and current < connection)
                or not required.issubset(sample)
                or receipt_key(sample) in seen or later <= previous
                or bid_at <= previous
                # A newly received continuous bid can cross the stop before the
                # next print. Keep the existing two-sided and trade clock checks.
                or (int(sample["last_trade_epoch"]) <= at.timestamp() and not (
                    direct and direct_stop_cents is not None and q.get("paper_stream")
                    and sample.get("paper_stream") == q["paper_stream"]
                    and sample.get("new_bid") is True and bid_at > at))):
            continue
        reconnected = current != connection
        # V5 allocates increasing stream IDs per connection. A freshly
        # stamped late callback cannot resurrect a retired subscription.
        incoming = _subscription(sample)
        if subscription is not None:
            if incoming is None:
                continue
            if not reconnected and incoming != subscription:
                if incoming[0] <= subscription[0] or incoming[1] < previous:
                    continue
        if current is not None:
            # A connection cannot move its start or overlap an accepted quote
            # from the previous feed. Reject before consuming the request ID.
            start = datetime.fromisoformat(sample["connection_start_utc"])
            if (reconnected and start <= previous) or (not reconnected and start != connected_at):
                continue
            connected_at = start
        # A validated replacement can supply a protective bid even when
        # switching feeds broke coverage within a single UTC second.
        if mode == "SPREAD_2R":
            # Do not combine a pre-entry side, a repeated price, or an old
            # subscription with new evidence. A gap restarts confirmation.
            if (reconnected or incoming != subscription or (later - previous).total_seconds() > 2
                    or offer - bid < result["wide_threshold_cents"]
                    or min(bid_at, datetime.fromisoformat(sample["ask_received_utc"])) <= previous):
                wide_at = None
            elif wide_at is None:
                wide_at = later
        if not reconnected and subscription is not None and incoming != subscription:
            result["resubscription_count"] += 1
        subscription = incoming
        if reconnected:
            result["reconnect_count"] += 1
            result["last_connection_epoch"] = connection = current
        # Count only empty whole UTC second buckets between accepted quotes.
        # The archive may end at any instant, so never infer trailing coverage.
        elapsed = (later - previous).total_seconds()
        missing = max(0, int(later.timestamp()) - int(previous.timestamp()) - 1)
        result["valid_observations"] += 1
        result["last_observed_utc"] = later.isoformat()
        result["missing_observation_seconds"] += missing
        result["max_observation_gap_s"] = max(result["max_observation_gap_s"], elapsed)
        previous = later
        seen.add(receipt_key(sample))
        required.update(provenance.intersection(sample))
        if explain:
            result["lowest_bid_cents"] = min(result["lowest_bid_cents"], bid)
            result["highest_bid_cents"] = max(result["highest_bid_cents"], bid)
        _progress(result["progress_seconds"], result, (later - at).total_seconds(), bid)
        if bid <= plan.stop:
            reason = "SAMPLED_STOP"
        elif candle_exit is not None:
            signal = candle_exit(later, sample)
            if not signal:
                continue
            result.update(signal)
            reason = signal["candle_reason"]
        elif abcd_closes is not None:
            # Independent comparison. No timeout or software trail. A close
            # is usable only when it was available by this bid observation.
            bar = abcd_closes(later, sample)
            if bar is None:
                continue
            opened, close = bar
            evaluated.add(opened)
            result["observed_bars"] = len(evaluated)
            if close < plan.trigger:
                reason = "ABCD_FAILED_BREAK"
            elif close >= target and bid >= target:
                reason = "ABCD_2R"
            else:
                continue
            result.update(bar_start_utc=opened.isoformat(), bar_close_cents=float(close))
        elif bid <= active:
            reason = "BREAKEVEN_STOP" if mode == "BREAKEVEN_2R" else "TRAILING_STOP"
        elif bid_at >= deadline:
            # The timed decision did not exist when a pre-deadline bid
            # arrived. Never price it retroactively from a later snapshot.
            # Existing protection and trails above still take precedence.
            result["timeout_to_bid_s"] = (bid_at - deadline).total_seconds()
            reason = "TEST_TIMEOUT"
        elif mode not in ("TRAIL_1R", "PRESSURE_TRAIL") and bid >= result["target_cents"]:
            reason = "TARGET_3R" if mode == "FIXED_3R" else "TARGET_2R"
        elif later >= deadline:
            # An existing target remains eligible on a pre-deadline bid.
            # Never initiate a new software trail after the deadline.
            continue
        elif (pressure is not None and not result["reconnect_count"]
              and not result["resubscription_count"] and (signal := pressure(at, bid_at))):
            result.update(signal)
            reason = "RED_VOLUME_5S"
        elif mode == "SPREAD_2R":
            if wide_at is None or later <= wide_at:
                continue
            reason = "PERSISTENT_WIDE_SPREAD"
            result.update(first_wide_utc=wide_at.isoformat(), exit_spread_cents=offer - bid)
        elif mode in ("FIXED_2R", "FIXED_3R", "PRESSURE_2R"):
            continue
        elif mode == "BREAKEVEN_2R":
            if bid >= ask + risk and active < ask:
                active = ask
                result["active_stop_cents"] = active
                events.append(dict(kind="BREAKEVEN_RAISED", utc=later.isoformat(),
                                   request_id=request, bid_cents=bid, stop_cents=active))
            continue
        else:
            if bid >= ask + risk and bid - risk > active:
                active = bid - risk
                result["active_stop_cents"] = active
                events.append(dict(kind="TRAIL_RAISED", utc=later.isoformat(),
                                   request_id=request, bid_cents=bid, stop_cents=active))
            continue
        _close(account, key, later, bid, reason)
        if account.available != plan.limit - ask + bid:
            raise ValueError("SIM cash mismatch")
        # A gap may cross the software trail and original protective stop
        # on a single bid. Attribute the fill to only the winning exit.
        trigger = plan.stop if reason == "SAMPLED_STOP" else None
        if reason in ("TRAILING_STOP", "BREAKEVEN_STOP"):
            trigger = active
        shortfall = trigger - bid if trigger is not None else None
        if trigger is not None:
            # A gap through both thresholds is one exit. Keep the distance
            # below the raised trail separate from protective fill shortfall.
            result.update(crossed_both_stops=active > plan.stop and bid <= plan.stop,
                          below_active_stop_cents=active - bid,
                          stop_shortfall_r=shortfall / risk)
        events.append(dict(kind=reason, utc=later.isoformat(), request_id=request,
                           bid_cents=bid, stop_cents=trigger, active_stop_cents=active,
                           stop_shortfall_cents=shortfall))
        result.update(exit_stop_cents=trigger, stop_shortfall_cents=shortfall,
                      exit_bid_to_snapshot_s=(later - bid_at).total_seconds(),
                      exit_observation_gap_s=elapsed, missing_seconds_before_exit=missing)
        result.update(state="FLAT", exit_reason=reason, exit_utc=later.isoformat(),
                      # A quiet first quote after recovery must not hide the gap.
                      exit_after_reconnect=result["reconnect_count"] > 0,
                      exit_on_reconnect=reconnected,
                      exit_id=request, bid_cents=bid, gross_cents=bid-ask)
        break
    if result["state"] == "OPEN_NO_OBSERVED_EXIT" and timed:
        # Never infer a fill or coverage from rejected samples or archive end.
        result["open_reason"] = (
            "AWAITING_POST_DEADLINE_BID" if previous >= deadline else
            "ENTRY_ONLY" if previous == at else "LAST_SAMPLE_BEFORE_DEADLINE"
        )
    return result


def review_liquidity_exits(archive):
    return _review_direct(archive)


def _review_direct(archive, bars=None, *, observe=None):
    """Reprice archived direct SIM entries. Never promote them to natural trades."""
    from collections import Counter, defaultdict
    from csv import DictReader
    from io import TextIOWrapper
    import json

    from src.market_data.candidate_identity import CandidateIdentity
    from .observation_replay import usable, stamp

    meta = json.loads(archive.read("metadata.json"))
    if meta.get("execution_allowed") is not False:
        raise ValueError("expected read-only recording")
    anchors = {}
    with archive.open("ross_tests.jsonl") as file:
        for line in file:
            entry = json.loads(line)
            if entry.get("lane") != "E3_DIRECT_SIM" or not entry.get("entry_utc"):
                continue
            key = entry["symbol"], entry["con_id"]
            if key in anchors or entry.get("execution_allowed") is not False or entry.get("shares") != 1:
                raise ValueError("ambiguous direct SIM entry")
            anchors[key] = entry
    paths = defaultdict(list)
    with TextIOWrapper(archive.open("seconds.csv")) as file:
        for request, row in enumerate(DictReader(file), 1):
            if row["state"] != "LIVE" or row["broker_error"] or row["feed_conflict"] not in ("", "False"):
                continue
            try:
                key = row["symbol"], int(row["con_id"])
                if key not in anchors or request < anchors[key]["entry_id"]:
                    continue
                q = dict(row, con_id=key[1], request_id=request, stream_id=int(row["stream_id"]),
                         frozen_utc=row["time_utc"], market_data_type=int(row["market_data_type"]),
                         feed_conflict=False)
                quote = usable(dict(q, direct_quote=q), direct=True)
                if quote:
                    paths[key].append(quote)
            except (ValueError, KeyError, TypeError, ArithmeticError, OSError):
                continue
    states = Counter()
    rows = []
    for key, anchor in anchors.items():
        stock = CandidateIdentity(key[0], con_id=key[1], currency="USD")
        path = paths[key]
        if (not path or path[0][3]["request_id"] != anchor["entry_id"]
                or path[0][0] != stamp(anchor["entry_utc"]) or path[0][2] != anchor["ask_cents"]
                or anchor["stop_cents"] != max(1, path[0][2] - max(1, path[0][2] // 100))):
            states["ENTRY_MISMATCH"] += 1
            continue
        pressure = None if bars is None else _pressure(bars.get(key, ()))
        comparison = compare_exits(stock, path, include_liquidity=True, pressure=pressure, include_3r=True)
        states[comparison["state"]] += 1
        outcomes = comparison["outcomes"]
        rows.append(dict(symbol=key[0], con_id=key[1], entry_utc=anchor["entry_utc"],
                         state=comparison["state"], policies={
                             mode: {k: result[k] for k in ("state", "issue", "protection_reason", "spread_r", "exit_reason", "exit_utc",
                                    "missing_observation_seconds", "max_observation_gap_s", "reconnect_count",
                                    "resubscription_count", "stop_shortfall_cents", "ask_cents", "stop_cents",
                                    "exit_observation_gap_s", "missing_seconds_before_exit", "exit_bid_to_snapshot_s",
                                    "highest_bid_cents", "lowest_bid_cents", "bid_cents", "stop_events",
                                    "gross_cents", "gross_r", "initial_risk_cents", "observed_mfe_r", "observed_mae_r", "wide_threshold_cents", "signal_utc", "red_green_ratio") if k in result}
                             for mode, result in outcomes.items()}))
    if bars is not None and "quote_events.csv" in archive.namelist():
        from .protective_bid import replay_callbacks
        replay_callbacks(archive, meta, rows, paths, anchors, _open_sim, observe=observe)
    return dict(lane="E3_DIRECT_SIM", execution_allowed=False, entries=len(anchors),
                states=dict(states), comparisons=rows)


def _pressure(events):
    """Two completed green 5s bars then a red bar exceeding both volumes.

    Research threshold only. At each bid inspect just the most recently
    closed interval. Reject mixed subscriptions and conflicting revisions.
    """
    def signal(entry, bid_at):
        end = int(bid_at.timestamp()) // 5 * 5
        if end - 15 < entry.timestamp():
            return None
        window = {}
        available = None
        for received, start, stream, prices, volume in events:
            if received >= bid_at:
                break
            if not end - 15 <= start < end:
                continue
            item = stream, prices, volume
            if window.setdefault(start, item) != item:
                return None
            available = received
        if len(window) != 3 or len({v[0] for v in window.values()}) != 1:
            return None
        a, b, c = (window[end - i] for i in (15, 10, 5))
        if (a[1][3] > a[1][0] and b[1][3] > b[1][0] and c[1][3] < c[1][0]
                and min(a[2], b[2]) > 0 and c[2] > max(a[2], b[2])):
            return dict(signal_utc=available.isoformat(),
                        red_green_ratio=float(c[2] / max(a[2], b[2])))
    return signal


def review_intrabar(archive, *, observe=None):
    """Direct SIM only. Keep pressure exits distinct from matched comparisons."""
    import json
    from collections import Counter, defaultdict

    meta = json.loads(archive.read("metadata.json"))
    epoch = meta.get("connection_epoch")
    bars = defaultdict(list)
    rejected = 0
    if "focus_bars.jsonl" in archive.namelist():
        with archive.open("focus_bars.jsonl") as source:
            for line in source:
                try:
                    row = json.loads(line)
                    if row["kind"] != "TRADES_5S":
                        continue
                    stream = row["request_id"]
                    start = int(str(row["start"]))
                    received = datetime.fromisoformat(row["received_utc"])
                    prices = tuple(Decimal(str(x)) for x in row["ohlc"])
                    o, high, low, close = prices
                    volume = Decimal(str(row["volume"]))
                    if (type(epoch) is not int or epoch <= 0 or row["connection_epoch"] != epoch
                            or row["execution_allowed"] is not False
                            or type(stream) is not int or stream <= 0
                            or type(row["con_id"]) is not int or start % 5
                            or received.utcoffset() is None or received.timestamp() < start + 5
                            or not 0 < low <= min(o, close) <= max(o, close) <= high < 10**10
                            or not 0 <= volume < 10**15 or volume != volume.to_integral_value()):
                        raise ValueError
                    bars[row["symbol"], row["con_id"]].append((received, start, stream, prices, volume))
                except (KeyError, TypeError, ArithmeticError, ValueError, OverflowError, OSError):
                    rejected += 1
    for events in bars.values():
        events.sort()
    result = _review_direct(archive, bars, observe=observe)
    counts = Counter()
    for row in result["comparisons"]:
        for mode, outcome in row["policies"].items():
            if outcome.get("exit_reason") == "RED_VOLUME_5S":
                counts[mode] += 1
    result.update(pressure_exits=dict(counts), rejected_bars=rejected,
                  valid_bars=sum(map(len, bars.values())))
    return result
