from decimal import Decimal

from shop import inventory
from shop.cart import Cart
from shop.orders import order_summary, place_order


def test_place_order_paid_by_card():
    inventory.STOCK["book"] = 3
    cart = Cart("dana")
    cart.add("book", "12.50", 2)
    order = place_order("o-1", cart, "card")
    assert order.amount == Decimal("29.75")
    assert order.paid == Decimal("30.20")
    assert order.status == "paid"
    assert inventory.stock_level("book") == 1


def test_place_order_paid_in_cash():
    inventory.STOCK["pen"] = 10
    cart = Cart("emil")
    cart.add("pen", "1.20", 5)
    order = place_order("o-2", cart, "cash")
    assert order.paid == order.amount == Decimal("7.14")
    assert order.method == "cash"


def test_order_summary():
    inventory.STOCK["book"] = 1
    cart = Cart("flo")
    cart.add("book", "12.50")
    order = place_order("o-3", cart, "cash")
    assert order_summary(order) == "Order o-3: 14.88 EUR [paid]"
