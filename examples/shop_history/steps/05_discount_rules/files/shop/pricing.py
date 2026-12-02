"""Line totals, tax and order totals."""

from decimal import Decimal

from shop.discounts import get_discount

from .money import round_money, to_decimal

TAX_RATE = Decimal("0.19")


def line_total(price, quantity):
    """Price times quantity, rounded to cents."""
    return round_money(to_decimal(price) * quantity)


def apply_tax(amount, rate=TAX_RATE):
    """Add VAT to a net amount."""
    return round_money(amount * (1 + rate))


def calculate_total(items, discount_code=None):
    """Return the gross total for a list of (price, quantity) pairs."""
    subtotal = Decimal("0")
    for price, quantity in items:
        subtotal += line_total(price, quantity)
    discount = get_discount(discount_code)
    if discount is not None:
        subtotal = discount.apply(subtotal)
    if subtotal < 0:
        subtotal = Decimal("0")
    total = apply_tax(subtotal)
    return round_money(total)
