"""Command-line demo: python -m shop.cli [card|cash] [--cancel]."""

import sys

from shop import inventory, orders
from shop.cart import Cart


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    method = "cash" if "cash" in args else "card"
    inventory.restock("book", 10)
    cart = Cart("cli")
    cart.add("book", "12.50", 2)
    order = orders.place_order("cli-1", cart, method)
    print(orders.order_summary(order))
    if "--cancel" in args:
        orders.cancel_order(order)
        print(orders.order_summary(order))
    return 0


if __name__ == "__main__":
    sys.exit(main())
