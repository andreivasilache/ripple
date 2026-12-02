from decimal import Decimal

from shop.money import format_money, round_money, to_decimal


def test_round_money_half_up():
    assert round_money("2.675") == Decimal("2.68")
    assert round_money(Decimal("1.005")) == Decimal("1.01")


def test_round_money_accepts_floats():
    assert round_money(0.1 + 0.2) == Decimal("0.30")


def test_to_decimal_keeps_decimals():
    value = Decimal("3.14159")
    assert to_decimal(value) is value


def test_format_money():
    assert format_money(12.5) == "12.50 EUR"
    assert format_money("3", currency="RON") == "3.00 RON"
