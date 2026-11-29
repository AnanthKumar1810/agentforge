from dataclasses import dataclass


@dataclass(frozen=True)
class User:
    user_id: int
    phone_number: str | None


def parse_user(payload: dict) -> User:
    """Parse a user record with a required ID and an optional phone number."""
    return User(payload["id"], payload["phone_number"])
