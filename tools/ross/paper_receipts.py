"""Retrospective evidence only. Never grants broker, risk or restart authority."""
from decimal import Decimal


def number(value):
    n = Decimal(str(value))
    if not n.is_finite():
        raise ValueError("nonfinite receipt")
    return n


def positive_id(value):
    if type(value) not in (int, str) or not str(value).isascii() or not str(value).isdigit():
        raise ValueError("invalid order identity")
    result = int(value)
    if not 0 < result < 2**31-1:
        raise ValueError("out of range")
    return result


def reconcile(events, decisions):
    """One supervised release. A risk pass or callback alone cannot establish a fill."""
    result = dict(state="MISSING_RESOLUTION", execution_allowed=False, paper_ready=False)
    try:
        def rows(kind):
            return [d for k, d in events if k == kind]

        end = rows("RELEASE_RESOLVED")
        if not end:
            return result
        if len(end) != 1 or events[-1][0] != "RELEASE_RESOLVED":
            return dict(result, state="AMBIGUOUS_RESOLUTION")
        owner = end[0]
        gate = owner["gate"]
        result["gate"] = gate
        if gate in ("PAPER_RELEASE_SHUTDOWN_NO_ENTRY", "PAPER_RELEASE_SHUTDOWN_CANCELLED_UNFILLED"):
            if rows("EXECUTION_OBSERVED"):
                return dict(result, state="UNEXPECTED_EXECUTION")
            return dict(result, state=gate.removeprefix("PAPER_RELEASE_SHUTDOWN_"))
        if gate not in ("PAPER_RELEASE_SHUTDOWN_FILL_PROTECTED", "PAPER_RELEASE_SHUTDOWN_FILL_CLOSED"):
            return dict(result, state="UNRESOLVED")
        result["terminal_inventory"] = "FLAT" if gate.endswith("_CLOSED") else "OPEN_PROTECTED"
        root = positive_id(owner["entry_id"])
        child, = map(positive_id, owner["child_ids"])
        cid, client = map(positive_id, (owner["con_id"], owner["client_id"]))
        if root == child or owner["family"] != "ABCD":
            raise ValueError("invalid ownership")
        entry, = rows("ORDER_SUBMITTED")
        if positive_id(entry["broker_order_id"]) != root:
            return dict(result, state="INCOMPLETE_RECEIPTS")
        cycle, symbol = entry["cycle"], entry["symbol"]
        if not cycle or not symbol or symbol != owner["symbol"] or not entry.get("decision_id"):
            return dict(result, state="ENTRY_IDENTITY_CONFLICT")
        links = [r for r in decisions if r["signal"]["cycle"] == cycle
                 and r["signal"]["symbol"] == symbol and r["signal"].get("setup_family_id") == "ABCD"
                 and r["signal"].get("trigger_ready") is not False
                 and (r.get("selection") or {}).get("contracts", {}).get(symbol) == cid
                 and symbol in r["selection"]["evaluated"]]
        risk = [(i,k) for i,(k,d) in enumerate(events) if k in ("RISK_APPROVED", "RISK_REJECTED")
                and d.get("decision_id") == entry["decision_id"] and d.get("symbol") == symbol
                and d.get("cycle") == cycle]
        if (len(links) != 1 or len(risk) != 1 or risk[0][1] != "RISK_APPROVED"
                or risk[0][0] >= events.index(("ORDER_SUBMITTED",entry))):
            return dict(result, state="UNBOUND_DECISION")
        review, = [r for r in rows("ENTRY_REVIEW") if r.get("con_id") == cid and r.get("symbol") == symbol]
        stop = number(review["stop"])
        if (review.get("family") != "ABCD" or number(review["quantity"]) != 1 or stop <= 0
                or number(links[0]["signal"]["stop_loss_price"]) != stop):
            return dict(result, state="PLAN_CONFLICT")
        result.update(symbol=symbol, cycle=cycle, con_id=cid, shadow_state=links[0]["state"])
        fills, charges, times = {}, {}, {}
        submitted = events.index(("ORDER_SUBMITTED", entry))
        sale_index = len(events)
        for i, (kind, d) in enumerate(events):
            if kind != "EXECUTION_OBSERVED":
                continue
            if d.get("con_id") != cid or d.get("client_id") != client:
                continue
            oid = positive_id(d["order_id"])
            if oid not in (root, child):
                continue
            if i <= submitted:
                return dict(result, state="EXECUTION_SEQUENCE_UNVERIFIED")
            if oid == child:
                sale_index = min(i, sale_index)
            identity = d["execution_id"]
            if not isinstance(identity, str) or not identity.strip():
                raise ValueError("no execution identity")
            side = "BOT" if oid == root else "SLD"
            if d["side"] != side or number(d["quantity"]) != 1 or number(d["price"]) <= 0:
                return dict(result, state="FILL_CONFLICT")
            if side == "SLD" and "BOT" not in times:
                return dict(result, state="EXECUTION_SEQUENCE_UNVERIFIED")
            times.setdefault(side, d.get("journal_time"))
            facts = (oid, number(d["price"]))
            if fills.setdefault(identity, facts) != facts:
                return dict(result, state="FILL_CONFLICT")
        for d in rows("COMMISSION"):
            identity = d["execution_id"]
            if identity not in fills:
                continue
            if d.get("conflict") or d.get("currency") != "USD":
                return dict(result, state="FEE_UNVERIFIED")
            value = number(d["amount"])
            if charges.setdefault(identity, value) != value:
                return dict(result, state="FEE_CONFLICT")
        buys = [price for order, price in fills.values() if order == root]
        sells = [price for order, price in fills.values() if order == child]
        if len(buys) != 1 or len(sells) > 1:
            return dict(result, state="FILL_EVIDENCE_INCOMPLETE")
        risk_unit = buys[0] - stop
        if risk_unit <= 0 or buys[0] > number(review["limit"]):
            return dict(result, state="ENTRY_PRICE_CONFLICT")
        result.update(buy=str(buys[0]), initial_risk=str(risk_unit))
        linked = links[0]
        if (linked.get("state") == "MATCHED" and not linked.get("shared_entry")
                and linked.get("con_id") == cid):
            fixed = linked["policies"]["FIXED_2R"]
            result["paper_buy_minus_shadow_ask_cents"] = str(buys[0]*100 - number(fixed["ask_cents"]))
        # A later cancellation, quantity change or price change invalidates a prior acknowledgement.
        observed = [d for kind, d in events[submitted+1:sale_index]
                    if kind == "ORDER_OBSERVED" and d.get("con_id") == cid
                    and d.get("client_id") == client and positive_id(d["order_id"]) == child]
        result["stop_ack_observed"] = False
        if observed:
            result["last_child_status"] = observed[-1].get("status")
        # A terminal status may precede its execution. It never supplies the missing fill or ack.
        if sells:
            while observed and observed[-1].get("status") == "Filled":
                observed.pop()
        if observed:
            d = observed[-1]
            result["stop_ack_observed"] = bool(
                (not times.get("SLD") or (d.get("journal_time") and d["journal_time"] < times["SLD"]))
                and d["side"] == "SELL" and d["order_type"] == "STP" and number(d["quantity"]) == 1
                and number(d["aux"]) == stop and d.get("status") in ("Submitted", "PreSubmitted"))
        if times.get("BOT") and ((result["terminal_inventory"] == "OPEN_PROTECTED" and not sells)
                                 or (result["terminal_inventory"] == "FLAT" and sells)):
            streams = (linked["selection"].get("streams") or {})
            stream = streams.get(symbol) if isinstance(streams, dict) else None
            result["_receipt_times"] = times["BOT"], times.get("SLD"), stream
            measurements = linked["selection"].get("measurements") or {}
            result["entry_context"] = dict(
                focus_source=linked.get("focus_source"), family=owner["family"],
                timeframe=linked["signal"].get("timeframe"),
                trigger_ready=linked["signal"].get("trigger_ready"),
                measurements=measurements.get(symbol) if isinstance(measurements, dict) else None)
        if result["terminal_inventory"] == "OPEN_PROTECTED":
            if sells:
                return dict(result, state="INVENTORY_CONFLICT")
            return dict(result, state="OPEN_PROTECTED" if result["stop_ack_observed"] else "MISSING_STOP_ACK")
        if not sells:
            return dict(result, state="MISSING_SELL_RECEIPT")
        gross = sells[0] - buys[0]
        result.update(sell=str(sells[0]), gross_usd=str(gross), gross_r=str(gross/risk_unit))
        if "paper_buy_minus_shadow_ask_cents" in result:
            result["paper_sell_minus_shadow_bid_cents"] = str(sells[0]*100 - number(fixed["bid_cents"]))
        if set(fills) != set(charges):
            return dict(result, state="MISSING_FEES")
        net = gross - sum(charges.values())
        return dict(result, state="CLOSED_RECEIPTS" if result["stop_ack_observed"] else "MISSING_STOP_ACK",
                    net_usd=str(net), net_r=str(net/risk_unit))
    except (ArithmeticError, KeyError, TypeError, ValueError, AttributeError):
        return dict(result, state="INCOMPLETE_RECEIPTS")
