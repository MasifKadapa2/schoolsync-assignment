"""Page cursors for rows and rejected values: an opaque token holding a version and a position.

    {"v": 3, "s": 200}  ->  "eyJ2IjozLCJzIjoyMDB9"

`s` is the _seq of the last item returned, so the next page is one indexed range scan
(WHERE _seq > 200), however deep the listing goes; OFFSET would read and skip every earlier row.
`v` pins the listing to one version, so a version activated halfway through a listing never
mixes into it. The token is not secret: tampering with it can only skip through the caller's
own rows, because the tenant check still applies to every request.
"""

import base64
import binascii
import json
from dataclasses import dataclass

MAX_TOKEN_LENGTH = 200  # a real token is under 40 characters


@dataclass(frozen=True)
class Cursor:
    version: int
    after_seq: int


class InvalidCursor(ValueError):
    """The token was not made by encode(): pass next_cursor back exactly as it came."""


def encode(cursor: Cursor) -> str:
    raw = json.dumps({"v": cursor.version, "s": cursor.after_seq}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode(token: str) -> Cursor:
    if not token or len(token) > MAX_TOKEN_LENGTH:
        raise InvalidCursor("cursor is empty or too long")
    try:
        data = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
        version, after = data["v"], data["s"]
    except (binascii.Error, UnicodeDecodeError, ValueError, KeyError, TypeError):
        raise InvalidCursor("cursor is not one this service made") from None
    # bool is a subclass of int in Python: refuse true/false explicitly.
    if not all(isinstance(n, int) and not isinstance(n, bool) for n in (version, after)):
        raise InvalidCursor("cursor is not one this service made")
    if version < 1 or after < 0:
        raise InvalidCursor("cursor is not one this service made")
    return Cursor(version, after)
