import pytest

from shop import inventory


def test_reserve_takes_units_out_of_stock():
    inventory.STOCK["mug"] = 5
    inventory.reserve("mug", 2)
    assert inventory.stock_level("mug") == 3


def test_reserve_fails_when_out_of_stock():
    inventory.STOCK["mug"] = 1
    with pytest.raises(ValueError):
        inventory.reserve("mug", 2)
