from decimal import Context, Decimal, localcontext


class CommissionModel:
    """
    Deterministic, per-share commission model.

    Applies a fixed cost per share based on trader type. The calculation is
    intentionally simple to remain replay-safe and free of external
    dependencies.
    """

    COMMISSION_PER_SHARE = {
        "SCALPER": 0.005,
        "MOMENTUM": 0.007,
    }

    @staticmethod
    def calculate_commission(trader_type: str, quantity: int) -> float:
        """
        Return the total round-trip commission for a trade.

        Commission applies on both entry and exit, so the per-share rate is
        multiplied by two. Unknown trader types default to zero commission to
        preserve backwards compatibility.
        """

        per_share = CommissionModel.COMMISSION_PER_SHARE.get(
            (trader_type or "").upper(), 0.0
        )
        try:
            share_count = abs(int(quantity))
        except (TypeError, ValueError):
            share_count = 0
        commission = share_count * per_share * 2
        return round(commission, 4)

    @staticmethod
    def estimate_us_stock_base_commission(
        *, plan: str, quantity: int, price_usd: Decimal
    ) -> Decimal:
        """Offline USD base estimate for one whole-share SMART order at one price.

        IBKR UK direct US stock schedule, reviewed 2026-12-14, notes 2 and 6:
        https://www.interactivebrokers.co.uk/en/index.php?f=49808
        TIERED_FIRST assumes the order stays entirely within the first
        300,000 monthly shares. Excludes third-party fees, special pricing,
        modifications and broker rounding. Never use as an all-fee ceiling,
        observed execution cost or permission to place an order.
        """
        if plan == "FIXED":
            rate, minimum = Decimal("0.005"), Decimal("1.00")
        elif plan == "TIERED_FIRST":
            rate, minimum = Decimal("0.0035"), Decimal("0.35")
        else:
            raise ValueError("Explicit FIXED or TIERED_FIRST plan required")
        if type(quantity) is not int or not 1 <= quantity <= 300_000:
            raise ValueError("Expected 1 to 300000 whole shares")
        if (not isinstance(price_usd, Decimal) or not price_usd.is_finite()
                or price_usd <= 0 or price_usd.adjusted() > 8
                or price_usd.as_tuple().exponent < -8):
            raise ValueError("Expected positive USD Decimal with up to 9 integer and 8 fractional digits")
        with localcontext(Context(prec=28)):
            cap = price_usd * quantity * Decimal("0.01")
            return min(cap, max(minimum, rate * quantity))


def one_share_cost_scenarios(*, bid, ask) -> dict:
    """Offline USD per-share sensitivity for one long MOMENTUM round trip.

    Assume the same quote on both legs, cross the spread once in total and
    apply the existing slippage model including its cent rounding. Estimate
    each order's base commission at its modeled fill. No observed costs,
    plan selection, third-party fees, FX, market movement or trade authority.
    Missing or unusable quotes yield no scenarios, never a zero-cost estimate.
    """
    from src.execution.slippage_model import SlippageModel

    def price(value):
        if type(value) not in (int, float, Decimal):
            return None
        amount = Decimal(str(value)) if type(value) is float else Decimal(value)
        if (not amount.is_finite() or amount <= 0 or amount.adjusted() > 8
                or amount.as_tuple().exponent < -8):
            return None
        return amount

    with localcontext(Context(prec=28)):
        bid_usd, ask_usd = price(bid), price(ask)
        if bid_usd is None or ask_usd is None or bid_usd > ask_usd:
            return {}
        entry = price(SlippageModel.apply_slippage(float(ask_usd), "LONG", "MOMENTUM", 1))
        exit_fill = price(SlippageModel.apply_slippage(float(bid_usd), "LONG", "MOMENTUM", -1))
        if entry is None or exit_fill is None or entry < ask_usd or exit_fill > bid_usd:
            return {}
        spread = ask_usd - bid_usd
        slippage = (entry - ask_usd) + (bid_usd - exit_fill)
        scenarios = {}
        for plan in ("FIXED", "TIERED_FIRST"):
            commission = sum(CommissionModel.estimate_us_stock_base_commission(
                plan=plan, quantity=1, price_usd=fill) for fill in (entry, exit_fill))
            scenarios[plan] = {
                "source": "OFFLINE_MODEL", "quantity": 1, "currency": "USD",
                "spread": float(spread), "slippage": float(slippage),
                "base_commission": float(commission),
                "round_trip_cost": float(spread + slippage + commission),
            }
        return scenarios
