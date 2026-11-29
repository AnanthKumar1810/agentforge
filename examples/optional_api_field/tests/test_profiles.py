import pytest
from profiles import User, parse_user


def test_absent_phone_is_optional():
    assert parse_user({"id": 17}) == User(17, None)


def test_provided_phone_is_preserved():
    assert parse_user({"id": 19, "phone_number": "01234"}) == User(19, "01234")


def test_id_remains_required():
    with pytest.raises(KeyError, match="id"):
        parse_user({"phone_number": "01234"})
