from unittest.mock import Mock

import pytest
from client import send_with_retry


def test_outage_stops_after_three_calls():
    send = Mock(side_effect=TimeoutError("transport timed out"))
    with pytest.raises(TimeoutError, match="transport timed out"):
        send_with_retry(send)
    assert send.call_count == 3


def test_success_on_last_allowed_attempt():
    send = Mock(side_effect=[ConnectionError(), TimeoutError(), "received"])
    assert send_with_retry(send) == "received"
    assert send.call_count == 3


def test_single_attempt_budget_is_honored():
    send = Mock(side_effect=ConnectionError("offline"))
    with pytest.raises(ConnectionError, match="offline"):
        send_with_retry(send, max_attempts=1)
    assert send.call_count == 1
