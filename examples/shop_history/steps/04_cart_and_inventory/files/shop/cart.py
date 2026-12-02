"""Shopping cart."""

from decimal import Decimal

from shop.pricing import calculate_total, line_total


class Cart:
    def __init__(self, customer):
        self.customer = customer
        self.items = []
        self.discount_code = None

    def add(self, sku, price, quantity=1):
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        self.items.append((sku, price, quantity))

    def apply_discount(self, code):
        self.discount_code = code

    def pairs(self):
        """The cart as (price, quantity) pairs, the shape pricing expects."""
        return [(price, quantity) for _, price, quantity in self.items]

    def subtotal(self):
        """Net amount before discounts and tax."""
        return sum((line_total(price, quantity) for _, price, quantity in self.items), Decimal("0"))

    def total(self):
        return calculate_total(self.pairs(), self.discount_code)
