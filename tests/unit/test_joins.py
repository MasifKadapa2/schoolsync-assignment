import pytest

from app.rules.joins import JoinStats, judge


def stats(**changes) -> JoinStats:
    base = {
        "left_rows": 100,
        "right_rows": 10,
        "left_unique": False,
        "right_unique": True,
        "left_non_empty": 100,
        "left_matched": 100,
        "double_counts": False,
    }
    return JoinStats(**(base | changes))


def test_a_many_to_one_join_that_always_matches_is_safe():
    result = judge(stats())
    assert (result.kind, result.match_rate, result.decision) == ("many_to_one", 1.0, "safe")


@pytest.mark.parametrize(
    "left_unique, right_unique, kind",
    [(True, True, "one_to_one"), (False, True, "many_to_one"), (True, False, "one_to_many"),
     (False, False, "many_to_many")],
)  # fmt: skip
def test_the_kind_comes_from_the_two_uniqueness_flags(left_unique, right_unique, kind):
    assert judge(stats(left_unique=left_unique, right_unique=right_unique)).kind == kind


def test_double_counting_is_never_safe_even_at_a_full_match():
    result = judge(stats(right_unique=False, double_counts=True))
    assert (result.match_rate, result.double_counts, result.decision) == (1.0, True, "unsafe")


def test_repeats_on_the_right_that_match_nothing_do_not_make_it_unsafe():
    result = judge(stats(right_unique=False, double_counts=False))
    assert (result.kind, result.decision) == ("many_to_many", "safe")


@pytest.mark.parametrize("matched, decision", [(95, "safe"), (94, "unsafe")])
def test_the_match_rate_edge_is_0_95(matched, decision):
    result = judge(stats(left_matched=matched))
    assert result.decision == decision


def test_no_left_values_means_a_match_rate_of_0():
    result = judge(stats(left_non_empty=0, left_matched=0))
    assert (result.match_rate, result.decision) == (0.0, "unsafe")


def test_the_result_has_exactly_the_contract_fields():
    assert set(judge(stats()).to_dict()) == {
        "left_rows", "right_rows", "left_unique", "right_unique", "match_rate", "kind", "double_counts", "decision",
    }  # fmt: skip
