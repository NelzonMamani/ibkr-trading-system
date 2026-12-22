"""Single-add counterfactual for P01 research. No account, sizing or order interface.

VTIX, Record Breaking Green Day! 05:53–06:42. The $4 add is inferred
from rounded averages. Replacement sequence and trim sizes were not reported.
All prices and costs are integer cents. Stress estimates are not loss bounds.
"""
from .three_engine_replay import positive


def scaling_study(*, shares, entry, stop, added, add_price, cap,
                  replacement="PENDING", trim=None, resize_confirmed=False,
                  stop_slippage_cents=0, fees_cents=0):
    """Stress an already filled add, then an optional (shares, cents) sale.

    Initial lot assumed covered. PENDING retains the old order only on its
    original quantity. CANCELLED models a gap with no stop. ACK means the
    replacement at rounded-up average covers the full new quantity.

    Each cost scenario applies adverse slippage per stopped share (floor
    zero price) and one all-in fee allowance for the entire path, including
    any trim. The trim price is an assumed fill. Original gross fields are
    unchanged. Excess protection may create a short of unknown cost, so a
    pending resize cannot establish net exit P&L or an under-cap result.
    """
    if not positive(shares, entry, stop, added, add_price, cap) or not stop < entry < add_price:
        raise ValueError("expected one long add into strength and positive risk inputs")
    if replacement not in ("PENDING", "CANCELLED", "ACK") or type(resize_confirmed) is not bool:
        raise ValueError("invalid protection evidence")
    if any(type(v) is not int or v < 0 for v in (stop_slippage_cents, fees_cents)):
        raise ValueError("expected nonnegative integer cents for costs")
    qty = shares + added
    cost = shares * entry + added * add_price
    revised = (cost + qty - 1) // qty
    if revised >= add_price:
        raise ValueError("no room below add price for revised stop")
    initial = shares * (entry - stop)
    # The old stop is not evidence the new shares have protection. Separately
    # show losses if every share could exit at the old level and if only the
    # original lot did so, with zero proceeds on the uncovered increment.
    old_level = cost - qty * stop
    pending_stress = cost - shares * stop
    covered, active = {"PENDING": (shares, stop), "CANCELLED": (0, None),
                       "ACK": (qty, revised)}[replacement]
    sold = proceeds = 0
    if trim is not None:
        if (replacement != "ACK" or not isinstance(trim, tuple) or len(trim) != 2
                or not positive(*trim) or trim[0] >= qty or trim[1] <= revised):
            raise ValueError("expected partial profit after confirmed replacement")
        sold, price = trim
        proceeds = sold * price
        if resize_confirmed:
            covered -= sold
    elif resize_confirmed:
        raise ValueError("resize without sale")

    remaining = qty - sold
    stress = max(0, cost - proceeds - min(covered, remaining) * (active or 0))
    peak = max(initial, pending_stress, stress)
    old_fill = max(0, stop - stop_slippage_cents)
    pending_cost = cost - shares * old_fill + fees_cents
    fill = max(0, active - stop_slippage_cents) if active is not None else None
    # Uncovered shares have zero recovery in the stress case. Never book
    # hypothetical proceeds from an oversell or treat it as a flat exit.
    net = proceeds + min(covered, remaining) * (fill or 0) - cost - fees_cents
    peak_cost = max(pending_cost, -net)
    excess = covered > remaining
    return dict(execution_allowed=False, initial_risk_cents=initial,
                stop_slippage_cents=stop_slippage_cents, fees_cents=fees_cents,
                stressed_stop_fill_cents=fill,
                net_at_stressed_stop_cents=net if covered == remaining else None,
                stressed_peak_loss_cents=None if excess else peak_cost,
                stressed_over_cap=True if peak_cost > cap else None if excess else False,
                old_level_risk_cents=old_level, pending_stress_cents=pending_stress,
                peak_stress_cents=peak, cap_cents=cap, peak_over_cap=peak > cap,
                replacement=replacement, requested_stop_cents=revised, active_stop_cents=active,
                remaining_shares=remaining, uncovered=max(0, remaining - covered),
                excess_stop_shares=max(0, covered - remaining),
                partial_gross_numerator=proceeds * qty - sold * cost,
                partial_gross_denominator=qty,
                gross_at_stop_cents=(proceeds + remaining * active - cost
                                     if covered == remaining else None))
