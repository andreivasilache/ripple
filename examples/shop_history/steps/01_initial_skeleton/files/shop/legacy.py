"""Pricing helpers from the 2024 storefront. Nothing uses them any more."""


def legacy_price(amount, tax_percent):
    """Gross price as a float (pre-Decimal era)."""
    return float(amount) * (1 + tax_percent / 100)
