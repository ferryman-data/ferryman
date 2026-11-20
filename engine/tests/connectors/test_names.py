import json
import os
from pathlib import Path

import pytest

from ferryman.connectors.names import upper_snake

# The cases the SPA's copy of the rule (web/src/lib/names.ts) is tested against: regenerate with
# FERRYMAN_UPDATE_CONTRACT=1 uv run pytest tests/connectors/test_names.py
CONTRACT = Path(__file__).resolve().parents[3] / "web" / "src" / "lib" / "names.contract.json"

CASES = {
    "orderId": "ORDER_ID",
    "order_id": "ORDER_ID",
    "OrderID": "ORDER_ID",
    "userID": "USER_ID",
    "HTTPServer": "HTTP_SERVER",
    "getHTTPResponse": "GET_HTTP_RESPONSE",
    "address2": "ADDRESS2",
    "address2Line": "ADDRESS2_LINE",
    "first name": "FIRST_NAME",
    "first-name": "FIRST_NAME",
    "first.name": "FIRST_NAME",
    "first  -- name": "FIRST_NAME",
    "__private__": "PRIVATE",
    "2fa": "_2FA",
    "ORDERS": "ORDERS",
    "orders": "ORDERS",
    "$amount": "AMOUNT",
    "prénom": None,
    "日付": None,
    "---": None,
    "": None,
}


@pytest.mark.parametrize(("name", "expected"), list(CASES.items()))
def test_a_name_in_upper_snake_case(name, expected):
    assert upper_snake(name) == expected


def test_every_upper_snake_name_can_be_written_without_quotes():
    import re

    for name in CASES:
        out = upper_snake(name)
        if out is not None:
            assert re.fullmatch(r"[A-Z_][A-Z0-9_]*", out), name


def test_the_spa_tests_the_same_cases():
    expected = [{"name": name, "upper_snake": out} for name, out in CASES.items()]
    if os.environ.get("FERRYMAN_UPDATE_CONTRACT"):
        CONTRACT.write_text(json.dumps(expected, indent=2, ensure_ascii=False) + "\n")
    assert json.loads(CONTRACT.read_text()) == expected, (
        "web/src/lib/names.contract.json is stale: FERRYMAN_UPDATE_CONTRACT=1 uv run pytest tests/connectors/test_names.py"
    )
