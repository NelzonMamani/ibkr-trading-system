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
