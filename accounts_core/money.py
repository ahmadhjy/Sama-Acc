"""Shared money precision for price and amount fields."""

from decimal import Decimal, InvalidOperation

# All price/amount fields store and accept three decimal places (e.g. 245.015).
MONEY_DECIMAL_PLACES = 3
MONEY_QUANT = Decimal("0.001")
MONEY_ZERO = Decimal("0.000")


def money_q(value) -> Decimal:
    """Quantize a value to the system money precision."""
    if value is None:
        return MONEY_ZERO
    try:
        d = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return MONEY_ZERO
    return d.quantize(MONEY_QUANT)
