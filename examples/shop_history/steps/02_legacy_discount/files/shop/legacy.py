"""Pricing helpers from the 2024 storefront. Nothing uses them any more."""


def legacy_price(amount, tax_percent):
    """Gross price as a float (pre-Decimal era)."""
    return float(amount) * (1 + tax_percent / 100)


def legacy_discount(amount, percent):
    """Discounted price as a float."""
    return float(amount) * (100 - percent) / 100
