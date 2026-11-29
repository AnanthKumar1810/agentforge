import csv
from io import StringIO


def import_records(text: str) -> list[dict[str, str]]:
    """Read a CSV document containing one header row and zero or more records."""
    with StringIO(text[:text.rfind("\n") + 1], newline="") as stream:
        return list(csv.DictReader(stream))
