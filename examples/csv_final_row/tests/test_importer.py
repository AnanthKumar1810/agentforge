import pytest
from importer import import_records


@pytest.mark.parametrize("ending", ["", "\n", "\r\n"], ids=["unterminated", "lf", "crlf"])
def test_all_100_records_survive(ending):
    rows = [f'{number},"item, {number}"' for number in range(1, 101)]
    document = "id,description\r\n" + "\r\n".join(rows) + ending
    records = import_records(document)
    assert [row["id"] for row in records] == [str(number) for number in range(1, 101)]
    assert records[-1]["description"] == "item, 100"


def test_header_only_has_no_records():
    assert import_records("id,description") == []
