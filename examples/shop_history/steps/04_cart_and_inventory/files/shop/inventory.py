"""In-memory stock levels."""

STOCK = {}


def stock_level(sku):
    return STOCK.get(sku, 0)


def reserve(sku, quantity):
    """Take `quantity` units out of stock, or fail if there are not enough."""
    available = stock_level(sku)
    if available < quantity:
        raise ValueError(f"not enough {sku}: {available} < {quantity}")
    STOCK[sku] = available - quantity


def restock(sku, quantity):
    """Put units back on the shelf (deliveries, cancelled orders)."""
    STOCK[sku] = stock_level(sku) + quantity
