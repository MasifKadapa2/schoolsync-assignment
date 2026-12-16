import pytest

from app.rules.activations import active_stack, rollback_target


@pytest.mark.parametrize(
    "log, active, target",
    [
        ([], [], None),
        ([(1, "activate")], [1], None),
        ([(1, "activate"), (2, "activate")], [1, 2], 1),
        ([(1, "activate"), (2, "activate"), (1, "rollback")], [1], None),  # back at 1: nothing before it
        ([(1, "activate"), (2, "activate"), (3, "activate"), (2, "rollback")], [1, 2], 1),
        ([(1, "activate"), (2, "activate"), (1, "rollback"), (3, "activate")], [1, 3], 1),
        ([(1, "activate"), (2, "activate"), (1, "activate")], [1, 2, 1], 2),
    ],
)
def test_rollback_walks_back_through_activations(log, active, target):
    assert active_stack(log) == active
    assert rollback_target(log) == target
