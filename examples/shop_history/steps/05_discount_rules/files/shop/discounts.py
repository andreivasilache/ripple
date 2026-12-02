"""Discount codes."""

from decimal import Decimal

from shop.money import round_money as rm


class Discount:
    """A discount code; subclasses decide how much to take off."""

    def __init__(self, code):
        self.code = code

    def apply(self, amount):
        return rm(amount - self.amount_off(amount))

    def amount_off(self, amount):
        return Decimal("0")


class PercentDiscount(Discount):
    def __init__(self, code, percent):
        super().__init__(code)
        self.percent = Decimal(percent)

    def amount_off(self, amount):
        return amount * self.percent / 100


class FixedDiscount(Discount):
    def __init__(self, code, value):
        super().__init__(code)
        self.value = Decimal(value)

    def amount_off(self, amount):
        return min(amount, self.value)


def get_discount(code):
    """Look up a discount code; unknown or empty codes give None."""
    if code == "SAVE10":
        return PercentDiscount(code, 10)
    if code == "MINUS5":
        return FixedDiscount(code, 5)
    return None
