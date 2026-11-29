from orders import create_order


def test_retry_returns_original_order_without_adding_one():
    orders = []
    first = create_order(orders, "pay-137", "keyboard")
    retry = create_order(orders, "pay-137", "keyboard")
    assert retry == first
    assert orders == [first]


def test_distinct_payments_for_same_item_remain_distinct():
    orders = []
    first = create_order(orders, "pay-A", "keyboard")
    second = create_order(orders, "pay-B", "keyboard")
    assert first.order_id != second.order_id
    assert [order.payment_key for order in orders] == ["pay-A", "pay-B"]
