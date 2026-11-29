from decimal import ROUND_HALF_UP, Decimal


def invoice_total(lines, discount_rate: Decimal, tax_rate: Decimal) -> Decimal:
    """Total (unit price, quantity) line items, then apply discount and sales tax."""
    subtotal = sum((price * quantity for price, quantity in lines), Decimal(0))
    discounted = subtotal * (1 - discount_rate)
    tax = subtotal * tax_rate
    return (discounted + tax).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
