"""ISO 4217 minor units: UCP amounts are integers in the currency's minor unit."""

from decimal import ROUND_HALF_UP, Decimal

# Exponents that differ from the common value of 2.
_CURRENCY_EXPONENTS = {
    "BIF": 0, "CLP": 0, "DJF": 0, "GNF": 0, "ISK": 0, "JPY": 0, "KMF": 0, "KRW": 0,
    "PYG": 0, "RWF": 0, "UGX": 0, "VND": 0, "VUV": 0, "XAF": 0, "XOF": 0, "XPF": 0,
    "BHD": 3, "IQD": 3, "JOD": 3, "KWD": 3, "LYD": 3, "OMR": 3, "TND": 3,
}


def exponent(currency: str) -> int:
    return _CURRENCY_EXPONENTS.get(currency.upper(), 2)


def to_minor_units(amount: float | Decimal | str, currency: str) -> int:
    """7999.0 NPR -> 799900."""
    scaled = Decimal(str(amount)) * (Decimal(10) ** exponent(currency))
    return int(scaled.quantize(Decimal(1), rounding=ROUND_HALF_UP))
