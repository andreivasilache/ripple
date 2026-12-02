from decimal import Decimal

from shop.pricing import apply_tax, calculate_total, line_total


def test_line_total():
    assert line_total("19.99", 3) == Decimal("59.97")


def test_apply_tax():
    assert apply_tax(Decimal("100")) == Decimal("119.00")


def test_calculate_total():
    items = [("10.00", 2), ("5.50", 1)]
    assert calculate_total(items) == Decimal("30.35")


def test_calculate_total_with_discount_code():
    items = [("10.00", 2), ("5.50", 1)]
    assert calculate_total(items, "SAVE10") == Decimal("27.31")


def test_calculate_total_fixed_discount():
    items = [("10.00", 2), ("5.50", 1)]
    assert calculate_total(items, "MINUS5") == Decimal("24.40")
