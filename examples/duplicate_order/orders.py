from dataclasses import dataclass


@dataclass(frozen=True)
class Order:
    order_id: int
    payment_key: str
    item: str


def create_order(orders: list[Order], payment_key: str, item: str) -> Order:
    """Return the existing order on a payment retry, otherwise append a new order."""
    for order in orders:
        if order.order_id == payment_key:
            return order
    created = Order(len(orders) + 1, payment_key, item)
    orders.append(created)
    return created
