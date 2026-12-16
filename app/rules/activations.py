"""Which version a rollback returns to, worked out from the activations log.

Read the log oldest first as a stack: `activate v` pushes v, `rollback` pops the version it rolled
back from. The top of the stack is the active version; the one under it was active before it,
and is where a rollback goes. So rolling back twice walks back through earlier activations, and
never "undoes" a rollback by returning to the version just rolled back from.
"""

from collections.abc import Iterable
from typing import Literal

Action = Literal["activate", "rollback"]


def active_stack(log: Iterable[tuple[int, Action]]) -> list[int]:
    stack: list[int] = []
    for version, action in log:
        if action == "activate":
            stack.append(version)
        elif stack:
            stack.pop()  # a rollback is logged with the version it restored, which is now on top
    return stack


def rollback_target(log: Iterable[tuple[int, Action]]) -> int | None:
    """The version that was active before the current one, or None if there is none."""
    stack = active_stack(log)
    return stack[-2] if len(stack) >= 2 else None
