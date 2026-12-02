# Expected answers for the `shop` demo repo

These are the exact answers Ripple's demo questions must give on the repo built by
`ripple.sample.build_sample_repo(dest)` (final state, HEAD below). The end-to-end test
(`tests/test_demo_questions.py`) should load the single ```json block at the bottom of this file
(e.g. `re.search(r"```json\n(.*?)\n```", text, re.S)`) and assert against it.

- **HEAD SHA:** `5c4e93fd4271c667167ea11aeb63beead024458f` (8 commits, 4 authors, branch `main`)
- **Python files:** 17 (`shop/` 10 incl. `__init__.py`, `tests/` 7 incl. `__init__.py`); 6 classes; 57 functions, 21 of them tests.

## How each number was obtained

| Answer | Source | Verified how |
|---|---|---|
| HEAD SHA, commits, authors | `git` | machine: built the repo twice, `git rev-parse HEAD`, `git log` |
| `reviewers` (blame) | `git blame --line-porcelain -L 22,33 HEAD -- shop/pricing.py` | machine |
| dynamic test → function links (`exercises`, the `dynamic` flags) | `coverage run` with `[run] dynamic_context = test_function`, `source = .`, then `coverage json --show-contexts`; executed lines mapped onto each function's `lineno..end_lineno` (AST); the empty `""` context (import time) ignored | machine |
| static `CALLS` edges (`calls`) | hand-resolved from the source with the rules below; every call expression in every function was dumped with `ast` and checked against the list | careful reading, cross-checked |
| `impact`, `tests_for` static flags, `dead_code`, `untested` | computed by a script from the edge lists above (BFS, `max_depth` 6) | derived |
| `import_cycles` | AST import edges (repo modules only) | machine |

Coverage context names come out as `tests.test_orders.test_place_order_paid_by_card`, i.e. exactly
the model's qualnames, because `tests/` is a package (`tests/__init__.py`) and pytest imports test
modules as `tests.<module>`.

## Call-resolution rules assumed

Calls resolve via local module names, imports (`import x`, `import x.y as z`, `from x import y`
including `from shop import inventory` where `y` is a submodule, aliases, relative imports),
`module_alias.func()`, `self.method()`, `super().method()`, `ClassName(...)` → `ClassName.__init__`,
the local-variable heuristic `p = ClassName(...); p.method()` and chained `ClassName(...).method()`.
Unresolvable calls (builtins, stdlib, `getattr(...)(...)`, methods on parameters or on values returned
by plain functions) produce no edge. Module-level code produces no edges.

Spots where a parser could plausibly differ (all resolved as below in this file):

- `shop.orders` uses `import shop.payments as payments` + `payments.pay_order(...)`; `shop.payments` uses
  `import shop.orders as orders` + `orders.mark_paid(...)` → edges to `shop.payments.pay_order` / `shop.orders.mark_paid`.
- `from shop import inventory` / `from shop import inventory, orders` (in `shop.orders`, `shop.cli`,
  `tests.test_inventory`, `tests.test_orders`) bind **submodules**; `inventory.reserve(...)` → `shop.inventory.reserve`.
- `from shop.money import round_money as rm` (in `shop.discounts`) + `rm(...)` → `shop.money.round_money`.
- `from .money import round_money, to_decimal` (relative, in `shop.pricing`).
- `processor = PaymentProcessor(); processor.charge(...)` (in `shop.payments.pay_order`) → `PaymentProcessor.__init__` and `PaymentProcessor.charge`.
- `cart = Cart("..."); cart.add(...)` in tests and `shop.cli.main` → `Cart.__init__`, `Cart.add`, ...
- `Discount("NONE").apply(...)` (chained, in `tests.test_discounts`) → `Discount.__init__`, `Discount.apply`.
- `super().__init__(code)` in `PercentDiscount.__init__` / `FixedDiscount.__init__` → `Discount.__init__`.
- `self.amount_off(amount)` inside `Discount.apply` → `Discount.amount_off` (the base method; overrides are not linked statically).
- **No edge** for: `getattr(self, f"_pay_{method}")(order.amount)` in `PaymentProcessor.charge`;
  `discount.apply(subtotal)` in `calculate_total` and in the discount tests (`discount` comes from `get_discount(...)`);
  `cart.pairs()` in `Order.__init__` (`cart` is a parameter); `self.items.append`, `STOCK.get`, `pytest.raises`, `Decimal`, `sum`, `min`, ...

## The scenarios

1. **Central function — `impact("shop.money.round_money")`:** 26 callers (12 non-test functions in
   7 modules: money, pricing, discounts, payments, cart, orders, cli; non-test max depth 3 —
   `shop.cli.main` and `shop.orders.place_order`; test max depth 4). Chain example:
   `test_place_order_paid_by_card → place_order → Order.__init__ → calculate_total → round_money`.
   *Static blind spot:* `PaymentProcessor.charge` and `shop.payments.pay_order` are **not** in the impact set,
   although charging by card runs `charge → _pay_card → round_money` — the `getattr` dispatch hides it.
   `_pay_card` itself appears (depth 1) but nothing above it does.
2. **Static vs dynamic — `tests_for("shop.payments.PaymentProcessor._pay_card")`:**
   only `tests.test_orders.test_place_order_paid_by_card`, `static: false, dynamic: true`.
   `_pay_card` (and `_pay_cash`) have no incoming `CALLS`, yet are **not** in `dead_code` because tests execute them.
   Also for `round_money`: `test_percent_discount` and `test_fixed_discount_never_goes_negative` are
   dynamic-only (they call `discount.apply(...)` on an object returned by `get_discount`).
3. **Review — `reviewers("shop.pricing.calculate_total")`** (lines 22–33 at HEAD, 12 lines):
   Alice 7 lines (commit `25f452c`, 2025-06-10, wrote it), Bob 5 lines (commit `20c3d6c`, 2026-01-14,
   replaced the hard-coded SAVE10 branch with discount rules).
4. **Dead code — `dead_code()`:** `shop.legacy.legacy_discount`, `shop.legacy.legacy_price`
   (Dave, 2025-04-17 and 2025-03-04; Dave has no commits after April 2025).
5. **Untested — `untested()`:** `shop.cli.main`, `shop.inventory.restock`, `shop.legacy.legacy_discount`,
   `shop.legacy.legacy_price`, `shop.orders.cancel_order`. `restock` is called by `cancel_order` and
   `cli.main` (and `cancel_order` by `cli.main`), so it is live code, just never tested; `main` is excluded
   from `dead_code` by definition. `untested` does not exclude dunders or `main`; every `__init__` is reached by some test.
6. **Import cycle — `import_cycles()`:** `[["shop.orders", "shop.payments"]]` (works at runtime: both
   sides use `import shop.x as x` and only touch attributes inside functions).

`tests_for("shop.pricing.calculate_total")`: 8 tests, all `static: true, dynamic: true`.
`tests_for("shop.inventory.restock")`: `[]`.

## History

| # | Date | Author | Message | Files |
|---|---|---|---|---|
| 1 | 2025-03-04 | Dave | Initial shop package skeleton | `.gitignore`, `README.md`, `pyproject.toml`, `shop/__init__.py`, `shop/legacy.py`, `tests/__init__.py` |
| 2 | 2025-04-17 | Dave | Add legacy discount helper | `shop/legacy.py` |
| 3 | 2025-06-10 | Alice | Add money helpers and order pricing | `shop/money.py`, `shop/pricing.py`, `tests/test_money.py`, `tests/test_pricing.py` |
| 4 | 2025-09-22 | Carol | Add shopping cart and stock levels | `shop/cart.py`, `shop/inventory.py`, `tests/test_cart.py`, `tests/test_inventory.py` |
| 5 | 2026-01-14 | Bob | Replace hard-coded SAVE10 with discount rules | `shop/discounts.py`, `shop/pricing.py`, `tests/test_cart.py`, `tests/test_discounts.py`, `tests/test_pricing.py` |
| 6 | 2026-04-08 | Carol | Add orders and card/cash payments | `shop/orders.py`, `shop/payments.py`, `tests/test_orders.py` |
| 7 | 2026-08-19 | Alice | Add printable order summaries | `shop/orders.py`, `tests/test_orders.py` |
| 8 | 2026-11-05 | Bob | Add CLI entry point and order cancellation | `README.md`, `pyproject.toml`, `shop/__init__.py`, `shop/cli.py`, `shop/orders.py` |

All 21 tests pass at HEAD (and at every commit from #3 on).

## Machine-readable answers

`calls` (static edges, caller → callees) and `exercises` (test → functions it executed) are reference
detail for debugging the parser/coverage stages; the question answers are the other keys.
`reviewers[].share` = lines / 12; `last_date` = date of that author's blamed commit.

```json
{
  "head_sha": "5c4e93fd4271c667167ea11aeb63beead024458f",
  "impact": {
    "shop.money.round_money": [
      {"qualname": "shop.discounts.Discount.apply", "depth": 1},
      {"qualname": "shop.money.format_money", "depth": 1},
      {"qualname": "shop.payments.PaymentProcessor._pay_card", "depth": 1},
      {"qualname": "shop.pricing.apply_tax", "depth": 1},
      {"qualname": "shop.pricing.calculate_total", "depth": 1},
      {"qualname": "shop.pricing.line_total", "depth": 1},
      {"qualname": "tests.test_money.test_round_money_accepts_floats", "depth": 1},
      {"qualname": "tests.test_money.test_round_money_half_up", "depth": 1},
      {"qualname": "shop.cart.Cart.subtotal", "depth": 2},
      {"qualname": "shop.cart.Cart.total", "depth": 2},
      {"qualname": "shop.orders.Order.__init__", "depth": 2},
      {"qualname": "shop.orders.order_summary", "depth": 2},
      {"qualname": "tests.test_discounts.test_base_discount_takes_nothing_off", "depth": 2},
      {"qualname": "tests.test_money.test_format_money", "depth": 2},
      {"qualname": "tests.test_pricing.test_apply_tax", "depth": 2},
      {"qualname": "tests.test_pricing.test_calculate_total", "depth": 2},
      {"qualname": "tests.test_pricing.test_calculate_total_fixed_discount", "depth": 2},
      {"qualname": "tests.test_pricing.test_calculate_total_with_discount_code", "depth": 2},
      {"qualname": "tests.test_pricing.test_line_total", "depth": 2},
      {"qualname": "shop.cli.main", "depth": 3},
      {"qualname": "shop.orders.place_order", "depth": 3},
      {"qualname": "tests.test_cart.test_cart_discount_code", "depth": 3},
      {"qualname": "tests.test_cart.test_cart_total_includes_tax", "depth": 3},
      {"qualname": "tests.test_orders.test_order_summary", "depth": 3},
      {"qualname": "tests.test_orders.test_place_order_paid_by_card", "depth": 4},
      {"qualname": "tests.test_orders.test_place_order_paid_in_cash", "depth": 4}
    ]
  },
  "tests_for": {
    "shop.money.round_money": [
      {"test": "tests.test_cart.test_cart_discount_code", "static": true, "dynamic": true},
      {"test": "tests.test_cart.test_cart_total_includes_tax", "static": true, "dynamic": true},
      {"test": "tests.test_discounts.test_base_discount_takes_nothing_off", "static": true, "dynamic": true},
      {"test": "tests.test_discounts.test_fixed_discount_never_goes_negative", "static": false, "dynamic": true},
      {"test": "tests.test_discounts.test_percent_discount", "static": false, "dynamic": true},
      {"test": "tests.test_money.test_format_money", "static": true, "dynamic": true},
      {"test": "tests.test_money.test_round_money_accepts_floats", "static": true, "dynamic": true},
      {"test": "tests.test_money.test_round_money_half_up", "static": true, "dynamic": true},
      {"test": "tests.test_orders.test_order_summary", "static": true, "dynamic": true},
      {"test": "tests.test_orders.test_place_order_paid_by_card", "static": true, "dynamic": true},
      {"test": "tests.test_orders.test_place_order_paid_in_cash", "static": true, "dynamic": true},
      {"test": "tests.test_pricing.test_apply_tax", "static": true, "dynamic": true},
      {"test": "tests.test_pricing.test_calculate_total", "static": true, "dynamic": true},
      {"test": "tests.test_pricing.test_calculate_total_fixed_discount", "static": true, "dynamic": true},
      {"test": "tests.test_pricing.test_calculate_total_with_discount_code", "static": true, "dynamic": true},
      {"test": "tests.test_pricing.test_line_total", "static": true, "dynamic": true}
    ],
    "shop.pricing.calculate_total": [
      {"test": "tests.test_cart.test_cart_discount_code", "static": true, "dynamic": true},
      {"test": "tests.test_cart.test_cart_total_includes_tax", "static": true, "dynamic": true},
      {"test": "tests.test_orders.test_order_summary", "static": true, "dynamic": true},
      {"test": "tests.test_orders.test_place_order_paid_by_card", "static": true, "dynamic": true},
      {"test": "tests.test_orders.test_place_order_paid_in_cash", "static": true, "dynamic": true},
      {"test": "tests.test_pricing.test_calculate_total", "static": true, "dynamic": true},
      {"test": "tests.test_pricing.test_calculate_total_fixed_discount", "static": true, "dynamic": true},
      {"test": "tests.test_pricing.test_calculate_total_with_discount_code", "static": true, "dynamic": true}
    ],
    "shop.payments.PaymentProcessor._pay_card": [
      {"test": "tests.test_orders.test_place_order_paid_by_card", "static": false, "dynamic": true}
    ],
    "shop.inventory.restock": []
  },
  "reviewers": {
    "shop.pricing.calculate_total": [
      {"author": "Alice", "email": "alice@example.com", "lines": 7, "share": 0.5833, "last_date": "2025-06-10"},
      {"author": "Bob", "email": "bob@example.com", "lines": 5, "share": 0.4167, "last_date": "2026-01-14"}
    ]
  },
  "dead_code": ["shop.legacy.legacy_discount", "shop.legacy.legacy_price"],
  "untested": ["shop.cli.main", "shop.inventory.restock", "shop.legacy.legacy_discount", "shop.legacy.legacy_price", "shop.orders.cancel_order"],
  "import_cycles": [["shop.orders", "shop.payments"]],
  "dead_code_details": [
    {"qualname": "shop.legacy.legacy_discount", "module": "shop.legacy", "last_author": "Dave", "last_date": "2025-04-17"},
    {"qualname": "shop.legacy.legacy_price", "module": "shop.legacy", "last_author": "Dave", "last_date": "2025-03-04"}
  ],
  "counts": {"commits": 8, "authors": 4, "modules_py_files": 17, "classes": 6, "functions": 57, "test_functions": 21, "calls": 74, "exercises": 148, "inherits": 2},
  "inherits": [["shop.discounts.PercentDiscount", "shop.discounts.Discount"], ["shop.discounts.FixedDiscount", "shop.discounts.Discount"]],
  "calls": {
    "shop.cart.Cart.subtotal": ["shop.pricing.line_total"],
    "shop.cart.Cart.total": ["shop.cart.Cart.pairs", "shop.pricing.calculate_total"],
    "shop.cli.main": ["shop.cart.Cart.__init__", "shop.cart.Cart.add", "shop.inventory.restock", "shop.orders.cancel_order", "shop.orders.order_summary", "shop.orders.place_order"],
    "shop.discounts.Discount.apply": ["shop.discounts.Discount.amount_off", "shop.money.round_money"],
    "shop.discounts.FixedDiscount.__init__": ["shop.discounts.Discount.__init__"],
    "shop.discounts.PercentDiscount.__init__": ["shop.discounts.Discount.__init__"],
    "shop.discounts.get_discount": ["shop.discounts.FixedDiscount.__init__", "shop.discounts.PercentDiscount.__init__"],
    "shop.inventory.reserve": ["shop.inventory.stock_level"],
    "shop.inventory.restock": ["shop.inventory.stock_level"],
    "shop.money.format_money": ["shop.money.round_money"],
    "shop.money.round_money": ["shop.money.to_decimal"],
    "shop.orders.Order.__init__": ["shop.pricing.calculate_total"],
    "shop.orders.cancel_order": ["shop.inventory.restock"],
    "shop.orders.order_summary": ["shop.money.format_money"],
    "shop.orders.place_order": ["shop.inventory.reserve", "shop.orders.Order.__init__", "shop.payments.pay_order"],
    "shop.payments.PaymentProcessor._pay_card": ["shop.money.round_money"],
    "shop.payments.PaymentProcessor.charge": ["shop.orders.mark_paid"],
    "shop.payments.pay_order": ["shop.payments.PaymentProcessor.__init__", "shop.payments.PaymentProcessor.charge"],
    "shop.pricing.apply_tax": ["shop.money.round_money"],
    "shop.pricing.calculate_total": ["shop.discounts.get_discount", "shop.money.round_money", "shop.pricing.apply_tax", "shop.pricing.line_total"],
    "shop.pricing.line_total": ["shop.money.round_money", "shop.money.to_decimal"],
    "tests.test_cart.test_cart_discount_code": ["shop.cart.Cart.__init__", "shop.cart.Cart.add", "shop.cart.Cart.apply_discount", "shop.cart.Cart.total"],
    "tests.test_cart.test_cart_rejects_zero_quantity": ["shop.cart.Cart.__init__", "shop.cart.Cart.add"],
    "tests.test_cart.test_cart_total_includes_tax": ["shop.cart.Cart.__init__", "shop.cart.Cart.add", "shop.cart.Cart.subtotal", "shop.cart.Cart.total"],
    "tests.test_discounts.test_base_discount_takes_nothing_off": ["shop.discounts.Discount.__init__", "shop.discounts.Discount.apply"],
    "tests.test_discounts.test_fixed_discount_never_goes_negative": ["shop.discounts.get_discount"],
    "tests.test_discounts.test_percent_discount": ["shop.discounts.get_discount"],
    "tests.test_discounts.test_unknown_code_gives_no_discount": ["shop.discounts.get_discount"],
    "tests.test_inventory.test_reserve_fails_when_out_of_stock": ["shop.inventory.reserve"],
    "tests.test_inventory.test_reserve_takes_units_out_of_stock": ["shop.inventory.reserve", "shop.inventory.stock_level"],
    "tests.test_money.test_format_money": ["shop.money.format_money"],
    "tests.test_money.test_round_money_accepts_floats": ["shop.money.round_money"],
    "tests.test_money.test_round_money_half_up": ["shop.money.round_money"],
    "tests.test_money.test_to_decimal_keeps_decimals": ["shop.money.to_decimal"],
    "tests.test_orders.test_order_summary": ["shop.cart.Cart.__init__", "shop.cart.Cart.add", "shop.orders.order_summary", "shop.orders.place_order"],
    "tests.test_orders.test_place_order_paid_by_card": ["shop.cart.Cart.__init__", "shop.cart.Cart.add", "shop.inventory.stock_level", "shop.orders.place_order"],
    "tests.test_orders.test_place_order_paid_in_cash": ["shop.cart.Cart.__init__", "shop.cart.Cart.add", "shop.orders.place_order"],
    "tests.test_pricing.test_apply_tax": ["shop.pricing.apply_tax"],
    "tests.test_pricing.test_calculate_total": ["shop.pricing.calculate_total"],
    "tests.test_pricing.test_calculate_total_fixed_discount": ["shop.pricing.calculate_total"],
    "tests.test_pricing.test_calculate_total_with_discount_code": ["shop.pricing.calculate_total"],
    "tests.test_pricing.test_line_total": ["shop.pricing.line_total"]
  },
  "exercises": {
    "tests.test_cart.test_cart_discount_code": ["shop.cart.Cart.__init__", "shop.cart.Cart.add", "shop.cart.Cart.apply_discount", "shop.cart.Cart.pairs", "shop.cart.Cart.total", "shop.discounts.Discount.__init__", "shop.discounts.Discount.apply", "shop.discounts.FixedDiscount.__init__", "shop.discounts.FixedDiscount.amount_off", "shop.discounts.get_discount", "shop.money.round_money", "shop.money.to_decimal", "shop.pricing.apply_tax", "shop.pricing.calculate_total", "shop.pricing.line_total"],
    "tests.test_cart.test_cart_rejects_zero_quantity": ["shop.cart.Cart.__init__", "shop.cart.Cart.add"],
    "tests.test_cart.test_cart_total_includes_tax": ["shop.cart.Cart.__init__", "shop.cart.Cart.add", "shop.cart.Cart.pairs", "shop.cart.Cart.subtotal", "shop.cart.Cart.total", "shop.discounts.get_discount", "shop.money.round_money", "shop.money.to_decimal", "shop.pricing.apply_tax", "shop.pricing.calculate_total", "shop.pricing.line_total"],
    "tests.test_discounts.test_base_discount_takes_nothing_off": ["shop.discounts.Discount.__init__", "shop.discounts.Discount.amount_off", "shop.discounts.Discount.apply", "shop.money.round_money", "shop.money.to_decimal"],
    "tests.test_discounts.test_fixed_discount_never_goes_negative": ["shop.discounts.Discount.__init__", "shop.discounts.Discount.apply", "shop.discounts.FixedDiscount.__init__", "shop.discounts.FixedDiscount.amount_off", "shop.discounts.get_discount", "shop.money.round_money", "shop.money.to_decimal"],
    "tests.test_discounts.test_percent_discount": ["shop.discounts.Discount.__init__", "shop.discounts.Discount.apply", "shop.discounts.PercentDiscount.__init__", "shop.discounts.PercentDiscount.amount_off", "shop.discounts.get_discount", "shop.money.round_money", "shop.money.to_decimal"],
    "tests.test_discounts.test_unknown_code_gives_no_discount": ["shop.discounts.get_discount"],
    "tests.test_inventory.test_reserve_fails_when_out_of_stock": ["shop.inventory.reserve", "shop.inventory.stock_level"],
    "tests.test_inventory.test_reserve_takes_units_out_of_stock": ["shop.inventory.reserve", "shop.inventory.stock_level"],
    "tests.test_money.test_format_money": ["shop.money.format_money", "shop.money.round_money", "shop.money.to_decimal"],
    "tests.test_money.test_round_money_accepts_floats": ["shop.money.round_money", "shop.money.to_decimal"],
    "tests.test_money.test_round_money_half_up": ["shop.money.round_money", "shop.money.to_decimal"],
    "tests.test_money.test_to_decimal_keeps_decimals": ["shop.money.to_decimal"],
    "tests.test_orders.test_order_summary": ["shop.cart.Cart.__init__", "shop.cart.Cart.add", "shop.cart.Cart.pairs", "shop.discounts.get_discount", "shop.inventory.reserve", "shop.inventory.stock_level", "shop.money.format_money", "shop.money.round_money", "shop.money.to_decimal", "shop.orders.Order.__init__", "shop.orders.mark_paid", "shop.orders.order_summary", "shop.orders.place_order", "shop.payments.PaymentProcessor.__init__", "shop.payments.PaymentProcessor._pay_cash", "shop.payments.PaymentProcessor.charge", "shop.payments.pay_order", "shop.pricing.apply_tax", "shop.pricing.calculate_total", "shop.pricing.line_total"],
    "tests.test_orders.test_place_order_paid_by_card": ["shop.cart.Cart.__init__", "shop.cart.Cart.add", "shop.cart.Cart.pairs", "shop.discounts.get_discount", "shop.inventory.reserve", "shop.inventory.stock_level", "shop.money.round_money", "shop.money.to_decimal", "shop.orders.Order.__init__", "shop.orders.mark_paid", "shop.orders.place_order", "shop.payments.PaymentProcessor.__init__", "shop.payments.PaymentProcessor._pay_card", "shop.payments.PaymentProcessor.charge", "shop.payments.pay_order", "shop.pricing.apply_tax", "shop.pricing.calculate_total", "shop.pricing.line_total"],
    "tests.test_orders.test_place_order_paid_in_cash": ["shop.cart.Cart.__init__", "shop.cart.Cart.add", "shop.cart.Cart.pairs", "shop.discounts.get_discount", "shop.inventory.reserve", "shop.inventory.stock_level", "shop.money.round_money", "shop.money.to_decimal", "shop.orders.Order.__init__", "shop.orders.mark_paid", "shop.orders.place_order", "shop.payments.PaymentProcessor.__init__", "shop.payments.PaymentProcessor._pay_cash", "shop.payments.PaymentProcessor.charge", "shop.payments.pay_order", "shop.pricing.apply_tax", "shop.pricing.calculate_total", "shop.pricing.line_total"],
    "tests.test_pricing.test_apply_tax": ["shop.money.round_money", "shop.money.to_decimal", "shop.pricing.apply_tax"],
    "tests.test_pricing.test_calculate_total": ["shop.discounts.get_discount", "shop.money.round_money", "shop.money.to_decimal", "shop.pricing.apply_tax", "shop.pricing.calculate_total", "shop.pricing.line_total"],
    "tests.test_pricing.test_calculate_total_fixed_discount": ["shop.discounts.Discount.__init__", "shop.discounts.Discount.apply", "shop.discounts.FixedDiscount.__init__", "shop.discounts.FixedDiscount.amount_off", "shop.discounts.get_discount", "shop.money.round_money", "shop.money.to_decimal", "shop.pricing.apply_tax", "shop.pricing.calculate_total", "shop.pricing.line_total"],
    "tests.test_pricing.test_calculate_total_with_discount_code": ["shop.discounts.Discount.__init__", "shop.discounts.Discount.apply", "shop.discounts.PercentDiscount.__init__", "shop.discounts.PercentDiscount.amount_off", "shop.discounts.get_discount", "shop.money.round_money", "shop.money.to_decimal", "shop.pricing.apply_tax", "shop.pricing.calculate_total", "shop.pricing.line_total"],
    "tests.test_pricing.test_line_total": ["shop.money.round_money", "shop.money.to_decimal", "shop.pricing.line_total"]
  }
}
```
