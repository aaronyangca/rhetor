import pytest

from app.llm.edits import EditFailed, apply_edits

DOC = "## A\n\n1. First seed\n2. Second seed\n\n## B\n\n3. Third seed\n"


def test_edits_apply_in_order_and_leave_the_rest_alone():
    out = apply_edits(DOC, [
        {"find": "2. Second seed\n", "replace": ""},
        {"find": "3. Third seed", "replace": "2. Third seed"},
    ])
    assert out == "## A\n\n1. First seed\n\n## B\n\n2. Third seed\n"


def test_whitespace_differences_are_tolerated():
    out = apply_edits(DOC, [{"find": "1.  First\nseed", "replace": "1. Better seed"}])
    assert "1. Better seed\n2. Second seed" in out


def test_an_ambiguous_find_is_refused():
    with pytest.raises(EditFailed):
        apply_edits(DOC, [{"find": "seed", "replace": "x"}])


def test_one_bad_edit_means_none_apply():
    with pytest.raises(EditFailed):
        apply_edits(DOC, [
            {"find": "1. First seed", "replace": "1. Changed"},
            {"find": "9. Missing", "replace": ""},
        ])


def test_empty_find_appends():
    assert apply_edits("a\n", [{"find": "", "replace": "b"}]) == "a\n\nb\n"
