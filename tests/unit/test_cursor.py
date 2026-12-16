import base64
import json

import pytest

from app.rules.cursor import Cursor, InvalidCursor, decode, encode


def token(data) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


@pytest.mark.parametrize("cursor", [Cursor(1, 0), Cursor(3, 200), Cursor(12, 9_999_999_999)])
def test_a_cursor_survives_the_round_trip(cursor):
    assert decode(encode(cursor)) == cursor


def test_tokens_are_url_safe_and_short():
    made = encode(Cursor(3, 249_875))
    assert len(made) < 40
    assert set(made) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "not base64!",
        "x" * 500,
        token([1, 2]),
        token({"v": 1}),
        token({"v": "1", "s": 2}),
        token({"v": 1, "s": 2.5}),
        token({"v": True, "s": 2}),
        token({"v": 0, "s": 2}),
        token({"v": 1, "s": -1}),
        base64.urlsafe_b64encode(b"\xff\xfe").decode(),
    ],
)
def test_anything_else_is_refused(bad):
    with pytest.raises(InvalidCursor):
        decode(bad)
