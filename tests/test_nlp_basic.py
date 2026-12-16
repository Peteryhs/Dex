from __future__ import annotations

import pytest

from dex.nlp.grammar import clean_target, parse_clause
from dex.nlp.itn import normalize, number_fold, strip_leading_filler
from dex.nlp.splitter import split
from dex.types import Intent
from tests.fakes import StubEmbedder


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("one seventeen", "117"),
        ("one one seven", "117"),
        ("three oh five", "305"),
        ("twenty twenty six", "2026"),
        ("one hundred and seventeen", "117"),
        ("two thousand twenty six", "2026"),
        ("math one seventeen", "math 117"),
        ("open one note", "open one note"),
        ("twenty one", "21"),
        ("oh", "oh"),
    ],
)
def test_normalize_numbers(text: str, expected: str) -> None:
    assert normalize(text) == expected


def test_number_fold_single_words() -> None:
    assert number_fold("Open One note") == "Open 1 note"
    assert number_fold("math one seventeen") == "math 117"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("um hey dex can you open zen please", "open zen"),
        (
            "Open Zen, and open Learn, then go to Math 117.",
            "Open Zen, and open Learn, then go to Math 117",
        ),
        ("  open   zen  ", "open zen"),
        ("okay so could you open zen", "open zen"),
        ("open zen and uh open learn", "open zen and open learn"),
        ("Hello world!?", "Hello world"),
    ],
)
def test_normalize_filler_and_case(text: str, expected: str) -> None:
    assert normalize(text) == expected


def test_strip_leading_filler_per_clause() -> None:
    assert strip_leading_filler("please open x") == "open x"
    assert strip_leading_filler("open x") == "open x"


def test_conversational_chains_and_shortcuts() -> None:
    text = normalize("I'd like you to open up Zen, and then would you switch back to it")
    clauses = split(text)
    assert clauses == ["open up Zen", "switch back to it"]
    assert parse_clause(clauses[0]).target == "Zen"
    assert parse_clause(clauses[1]).intent is Intent.FOCUS
    assert parse_clause("find on page").combo == "ctrl+f"
    assert parse_clause("save as").combo == "ctrl+shift+s"
    assert split("tell hermes to open up Zen and switch back to it") == [
        "tell hermes to open up Zen and switch back to it"
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "open zen, and open learn, then go to math 117",
            ["open zen", "open learn", "go to math 117"],
        ),
        (
            "open zen and open learn and then go to math 117",
            ["open zen", "open learn", "go to math 117"],
        ),
        ("open pull and push docs", ["open pull and push docs"]),
        (
            "tell it to pull and push, then open spotify",
            ["tell it to pull and push, then open spotify"],
        ),
        (
            "switch to hermes agent, tell it to push the code",
            ["switch to hermes agent", "tell it to push the code"],
        ),
        ("kill spotify and close discord", ["kill spotify", "close discord"]),
        ("open zen and please open learn", ["open zen", "open learn"]),
        ("search for cats and dogs then open zen", ["search for cats and dogs then open zen"]),
        ("gemini", ["gemini"]),
        ("", []),
    ],
)
def test_split(text: str, expected: list[str]) -> None:
    assert split(text) == expected


def test_parse_verbs_and_flags() -> None:
    assert parse_clause("force kill Spotify").force is True
    assert parse_clause("force kill Spotify").intent is Intent.KILL
    kill = parse_clause("kill spotify")
    assert kill.intent is Intent.KILL and not kill.force
    assert parse_clause("terminate spotify").intent is Intent.KILL
    assert parse_clause("close spotify").intent is Intent.CLOSE
    assert parse_clause("restart discord").intent is Intent.RESTART
    assert parse_clause("go back to zen").intent is Intent.FOCUS
    assert parse_clause("go to math 117").intent is Intent.GOTO
    assert parse_clause("click on MATH 117").target == "MATH 117"
    assert parse_clause("search for llama weights").target == "llama weights"
    assert parse_clause("google llama weights").intent is Intent.SEARCH


def test_parse_implicit_open() -> None:
    p = parse_clause("gemini")
    assert p.intent is Intent.OPEN and p.implicit and p.target == "gemini"


def test_clean_target() -> None:
    assert clean_target("google's vertex ai model garden page") == "google vertex ai model garden"
    assert clean_target("the my learn website") == "learn"
    assert clean_target("zen browser") == "zen browser"
    assert clean_target("the gemini app") == "gemini"


@pytest.mark.parametrize(
    ("clause", "payload"),
    [
        ("tell it to push the code to GitHub", "push the code to GitHub"),
        ("tell hermes to pull and push the code", "pull and push the code"),
        ("tell hermes agent that the build is green", "the build is green"),
        ("ask hermes agent what changed", "what changed"),
    ],
)
def test_parse_tell(clause: str, payload: str) -> None:
    p = parse_clause(clause, ["hermes", "hermes agent"])
    assert p.intent is Intent.TELL
    assert p.payload == payload


def test_embedding_fallback_never_destructive() -> None:
    emb = StubEmbedder(synonyms={"obliterate": "kill", "nuke": "restart"})
    p = parse_clause("obliterate spotify", embedder=emb)
    assert p.intent in {Intent.OPEN, Intent.GOTO, Intent.FOCUS, Intent.SEARCH}
    assert p.intent not in {Intent.KILL, Intent.CLOSE, Intent.RESTART}


def test_embedding_fallback_maps_to_safe_verb() -> None:
    emb = StubEmbedder(synonyms={"boot": "launch"})
    p = parse_clause("boot spotify", embedder=emb)
    assert p.intent is Intent.OPEN and p.target == "spotify" and not p.implicit
