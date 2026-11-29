from decimal import Decimal

import pytest
from invoice import invoice_total


@pytest.mark.parametrize(("lines", "discount", "tax", "expected"), [
    ([("350", 2), ("150", 2)], "0.10", "0.18", "1062.00"),
    ([("19.99", 3), ("2.50", 1)], "0.15", "0.075", "57.08"),
    ([("18.50", 2)], "1", "0.20", "0.00"),
    ([("0.05", 1)], "0", "0.10", "0.06"),
], ids=["discount-before-tax", "mixed-line-items", "full-discount", "round-last"])
def test_invoice_total(lines, discount, tax, expected):
    prices = [(Decimal(price), quantity) for price, quantity in lines]
    assert invoice_total(prices, Decimal(discount), Decimal(tax)) == Decimal(expected)
