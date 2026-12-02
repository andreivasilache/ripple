from decimal import Decimal

import pytest

from shop.cart import Cart


def test_cart_total_includes_tax():
    cart = Cart("alice")
    cart.add("book", "12.50", 2)
    cart.add("pen", "1.20")
    assert cart.subtotal() == Decimal("26.20")
    assert cart.total() == Decimal("31.18")


def test_cart_rejects_zero_quantity():
    cart = Cart("bob")
    with pytest.raises(ValueError):
        cart.add("book", "12.50", 0)


def test_cart_discount_code():
    cart = Cart("carol")
    cart.add("book", "12.50", 2)
    cart.apply_discount("MINUS5")
    assert cart.total() == Decimal("23.80")
