"""Single-add counterfactual for P01 research. No account, sizing or order interface.

VTIX, Record Breaking Green Day! 05:53–06:42. The $4 add is inferred
from rounded averages. Replacement sequence and trim sizes were not reported.
All figures are gross integer cents. Slippage, fees and gaps are not bounded.
"""
from .three_engine_replay import positive


def scaling_study(*, shares, entry, stop, added, add_price, cap,
                  replacement="PENDING", trim=None, resize_confirmed=False):
    """Stress an already filled add, then an optional (shares, cents) sale.

    Initial lot assumed covered. PENDING retains the old order only on its
    original quantity. CANCELLED models a gap with no stop. ACK means the
    replacement at rounded-up average covers the full new quantity.
    """
    if not positive(shares, entry, stop, added, add_price, cap) or not stop < entry < add_price:
        raise ValueError("expected one long add into strength and positive risk inputs")
    if replacement not in ("PENDING", "CANCELLED", "ACK") or type(resize_confirmed) is not bool:
        raise ValueError("invalid protection evidence")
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
    return dict(execution_allowed=False, initial_risk_cents=initial,
                old_level_risk_cents=old_level, pending_stress_cents=pending_stress,
                peak_stress_cents=peak, cap_cents=cap, peak_over_cap=peak > cap,
                replacement=replacement, requested_stop_cents=revised, active_stop_cents=active,
                remaining_shares=remaining, uncovered=max(0, remaining - covered),
                excess_stop_shares=max(0, covered - remaining),
                partial_gross_numerator=proceeds * qty - sold * cost,
                partial_gross_denominator=qty,
                gross_at_stop_cents=(proceeds + remaining * active - cost
                                     if covered == remaining else None))
