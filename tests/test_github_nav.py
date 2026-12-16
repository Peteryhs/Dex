from collections.abc import Iterator

import pytest

from dex.adapters import github_nav


@pytest.fixture(autouse=True)
def clear_cache() -> Iterator[None]:
    github_nav._cache.clear()
    yield
    github_nav._cache.clear()


def test_root_and_recursive_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fetch(url: str) -> object:
        calls.append(url)
        return {
            "tree": [{"path": "README.md", "type": "blob"}, {"path": "src/x.py", "type": "blob"}],
            "truncated": False,
        }

    monkeypatch.setattr(github_nav, "_fetch", fetch)
    assert github_nav.resolve_github("o/r", "readme").endswith("README.md")
    assert github_nav.resolve_github("o/r", "readme").endswith("README.md")
    assert github_nav.resolve_github("o/r", "file:x.py").endswith("src/x.py")
    assert len(calls) == 2
    assert calls[0].endswith("/git/trees/HEAD")
    assert calls[1].endswith("?recursive=1")


def test_exact_nested(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fetch(url: str) -> object:
        calls.append(url)
        return {"type": "file", "path": "src/a b.py"}

    monkeypatch.setattr(github_nav, "_fetch", fetch)
    assert github_nav.resolve_github("o/r", "file:src/a b.py").endswith("src/a%20b.py")
    assert "/contents/src/a%20b.py?ref=HEAD" in calls[0]


def test_ambiguous_and_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        github_nav,
        "_fetch",
        lambda url: {
            "tree": [{"path": "a/x", "type": "blob"}, {"path": "b/x", "type": "blob"}],
            "truncated": False,
        },
    )
    with pytest.raises(ValueError, match="Multiple"):
        github_nav.resolve_github("o/r", "file:x")
    github_nav._cache.clear()
    monkeypatch.setattr(github_nav, "_fetch", lambda url: {"tree": [], "truncated": True})
    with pytest.raises(ValueError, match="truncated"):
        github_nav.resolve_github("o/r", "file:missing")


def test_project_search(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        github_nav,
        "_fetch",
        lambda url: {
            "total_count": 1,
            "incomplete_results": False,
            "items": [{"name": "Dex", "full_name": "owner/Dex"}],
        },
    )
    assert github_nav.resolve_project("dex") == "owner/Dex"
    monkeypatch.setattr(
        github_nav,
        "_fetch",
        lambda url: {
            "total_count": 2,
            "incomplete_results": False,
            "items": [{"name": "dex", "full_name": "a/dex"}, {"name": "dex", "full_name": "b/dex"}],
        },
    )
    with pytest.raises(ValueError, match="a/dex"):
        github_nav.resolve_project("dex")
    monkeypatch.setattr(
        github_nav,
        "_fetch",
        lambda url: {"total_count": 101, "incomplete_results": False, "items": []},
    )
    with pytest.raises(ValueError, match="Too many"):
        github_nav.resolve_project("dex")


@pytest.mark.parametrize(
    "repo,target",
    [("o/r/extra", "readme"), ("o/..", "readme"), ("o/r", "file:../x"), ("o/r", "other")],
)
def test_invalid_input(repo: str, target: str) -> None:
    with pytest.raises(ValueError):
        github_nav.resolve_github(repo, target)
