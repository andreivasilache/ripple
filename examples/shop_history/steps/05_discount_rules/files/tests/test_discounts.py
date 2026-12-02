from decimal import Decimal

from shop.discounts import Discount, get_discount


def test_base_discount_takes_nothing_off():
    assert Discount("NONE").apply(Decimal("10.004")) == Decimal("10.00")


def test_percent_discount():
    discount = get_discount("SAVE10")
    assert discount.apply(Decimal("80")) == Decimal("72.00")


def test_fixed_discount_never_goes_negative():
    discount = get_discount("MINUS5")
    assert discount.apply(Decimal("3")) == Decimal("0.00")


def test_unknown_code_gives_no_discount():
    assert get_discount("NOPE") is None
    assert get_discount(None) is None
