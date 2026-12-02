"""Payment processing. Methods are dispatched by name: charge(order, "card") runs _pay_card."""

from decimal import Decimal

import shop.orders as orders
from shop.money import round_money

CARD_FEE = Decimal("0.015")


class PaymentProcessor:
    def __init__(self, card_fee=CARD_FEE):
        self.card_fee = card_fee

    def charge(self, order, method="card"):
        """Charge an order with the given method ("card" or "cash")."""
        amount = getattr(self, f"_pay_{method}")(order.amount)
        orders.mark_paid(order, method, amount)
        return amount

    def _pay_card(self, amount):
        fee = amount * self.card_fee
        return round_money(amount + fee)

    def _pay_cash(self, amount):
        return amount


def pay_order(order, method="card"):
    processor = PaymentProcessor()
    return processor.charge(order, method)
