from __future__ import annotations

from dex.nlp import ax_ranker
from dex.types import AxNode
from tests.fakes import StubEmbedder


def node(i: str, name: str, role: str = "link", in_viewport: bool = True) -> AxNode:
    return AxNode(id=i, name=name, role=role, in_viewport=in_viewport)


COURSES = [
    node("a", "MATH 115"),
    node("b", "MATH 117 Tutorial Notes"),
    node("c", "MATH 117"),
    node("d", "Settings"),
    node("e", "CS 135"),
]


def test_exact_name_wins_over_decoys() -> None:
    hit = ax_ranker.best("math 117", COURSES)
    assert hit is not None and hit.node.id == "c"


def test_digit_lock_never_picks_other_number() -> None:
    nodes = [node("a", "MATH 115"), node("b", "MATH 119"), node("c", "Math notes")]
    assert ax_ranker.best("math 117", nodes) is None
    ranked = ax_ranker.rank("math 117", nodes)
    assert not any(r.accepted for r in ranked)
    assert all(not r.digit_ok for r in ranked if r.node.id in {"a", "b"})


def test_spoken_numbers_fold_on_both_sides() -> None:
    nodes = [node("a", "MATH 115"), node("b", "Math one seventeen")]
    hit = ax_ranker.best("math 117", nodes)
    assert hit is not None and hit.node.id == "b"
    hit = ax_ranker.best("math one seventeen", [node("x", "MATH 117")])
    assert hit is not None and hit.node.id == "x"


def test_duplicate_names_prefer_link_then_viewport_then_dom_order() -> None:
    nodes = [
        node("generic", "MATH 117", role="generic"),
        node("offscreen", "MATH 117", role="link", in_viewport=False),
        node("first", "MATH 117", role="link"),
        node("second", "MATH 117", role="link"),
    ]
    order = [r.node.id for r in ax_ranker.rank("math 117", nodes)]
    assert order == ["first", "second", "offscreen", "generic"]


def test_shadowed_nodes_same_name_do_not_trigger_embedding() -> None:
    emb = StubEmbedder()
    nodes = [node("a", "MATH 117"), node("b", "MATH 117"), node("c", "Unrelated thing")]
    hit = ax_ranker.best("math 117", nodes, emb)
    assert hit is not None and hit.node.id == "a"
    assert emb.calls == 0


def test_embedding_skipped_when_lexical_is_confident() -> None:
    emb = StubEmbedder()
    hit = ax_ranker.best("math 117", COURSES, emb)
    assert hit is not None and hit.node.id == "c"
    assert emb.calls == 0


def test_embedding_invoked_when_lexical_is_weak() -> None:
    emb = StubEmbedder()
    nodes = [node("a", "Class timetable"), node("b", "Grades"), node("c", "Dropbox")]
    ax_ranker.rank("course schedule", nodes, emb)
    assert emb.calls == 1


def test_embedding_invoked_when_margin_is_small() -> None:
    emb = StubEmbedder()
    nodes = [node("a", "Course Content"), node("b", "Course Contents"), node("c", "Grades")]
    ax_ranker.rank("course content", nodes, emb)
    assert emb.calls == 1


def test_cosine_accept_when_lexical_fails() -> None:
    emb = StubEmbedder(synonyms={"timetable": "schedule"})
    nodes = [node("a", "Timetable"), node("b", "Grades")]
    hit = ax_ranker.best("schedule", nodes, emb)
    assert hit is not None and hit.node.id == "a" and hit.cosine is not None


def test_cosine_never_overrides_digit_lock() -> None:
    emb = StubEmbedder(synonyms={"course": "class"})
    nodes = [node("a", "class 115")]
    assert ax_ranker.best("course 117", nodes, emb) is None


def test_empty_nodes() -> None:
    assert ax_ranker.rank("anything", []) == []


def test_structural_references_select_visible_matching_role_in_order() -> None:
    nodes = [
        node("hidden", "Save", "button", False),
        node("link", "Save", "link"),
        node("a", "Save", "button"),
        node("b", "Save", "button"),
    ]
    assert ax_ranker.best("second Save button", nodes).node.id == "b"  # type: ignore[union-attr]
    assert ax_ranker.best("last Save button", nodes).node.id == "b"  # type: ignore[union-attr]
    assert ax_ranker.best("Save link", nodes).node.id == "link"  # type: ignore[union-attr]
    assert ax_ranker.best("Save button", nodes) is None
    assert ax_ranker.best("third Save button", nodes) is None


def test_structural_references_do_not_fuzz_or_override_exact_names() -> None:
    nodes = [node("a", "Save changes", "button"), node("b", "First button", "button")]
    assert ax_ranker.best("Save button", nodes) is None
    assert ax_ranker.best("First button", nodes).node.id == "b"  # type: ignore[union-attr]


def test_duplicate_literal_structural_names_are_ambiguous() -> None:
    nodes = [node("a", "First button"), node("b", "First button")]
    assert ax_ranker.best("First button", nodes) is None


def test_contextual_repeated_controls_require_unique_match() -> None:
    nodes = [
        AxNode("1", "Edit", "button", context="Budget Edit"),
        AxNode("2", "Edit", "button", context="Forecast Edit"),
    ]
    hit = ax_ranker.best("Edit next to Budget", nodes)
    assert hit and hit.node.id == "1"
    assert ax_ranker.best("Edit next to Missing", nodes) is None
    nodes.append(AxNode("3", "Edit", "button", context="Budget Edit"))
    assert ax_ranker.best("Edit next to Budget", nodes) is None


def test_context_preserves_phrase_order_and_supports_roles() -> None:
    nodes = [
        AxNode("a", "Edit", "link", context="Annual Budget"),
        AxNode("b", "Edit", "button", context="Annual Budget"),
        AxNode("c", "Edit", "button", context="Budget Annual"),
    ]
    assert ax_ranker.best("Edit next to Annual Budget", nodes) is None
    hit = ax_ranker.best("the edit button beside Annual Budget", nodes)
    assert hit and hit.node.id == "b"
    assert ax_ranker.best("Edit next to missing", nodes) is None


def test_repeated_controls_embed_only_distinct_labels_and_keep_positions() -> None:
    emb = StubEmbedder(synonyms={"change": "edit"})
    nodes = [node(str(i), "Edit" if i % 2 == 0 else "Save") for i in range(500)]
    ranked = ax_ranker.rank("change", nodes, emb)
    assert emb.texts == ["change", "edit", "save"]
    assert len(ranked) == 500
    assert [r.node.id for r in ranked if r.accepted] == [str(i) for i in range(0, 500, 2)]
