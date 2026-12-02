"""Placing, paying and cancelling orders."""

import shop.payments as payments
from shop import inventory
from shop.money import format_money
from shop.pricing import calculate_total


class Order:
    def __init__(self, order_id, cart):
        self.order_id = order_id
        self.cart = cart
        self.status = "new"
        self.method = None
        self.paid = None
        self.amount = calculate_total(cart.pairs(), cart.discount_code)


def place_order(order_id, cart, method="card"):
    """Reserve stock, create the order and charge it."""
    for sku, _, quantity in cart.items:
        inventory.reserve(sku, quantity)
    order = Order(order_id, cart)
    payments.pay_order(order, method)
    return order


def mark_paid(order, method, amount):
    order.status = "paid"
    order.method = method
    order.paid = amount


def order_summary(order):
    return f"Order {order.order_id}: {format_money(order.amount)} [{order.status}]"


def cancel_order(order):
    """Cancel an order and put its items back in stock."""
    for sku, _, quantity in order.cart.items:
        inventory.restock(sku, quantity)
    order.status = "cancelled"
