"""Offline planning for scoped destinations. Network lookups run only at execution."""

from __future__ import annotations

import re
from urllib.parse import unquote, urljoin, urlsplit

from dex.adapters.url_resolver import UrlResolver
from dex.nlp.grammar import literal_url, match_verb
from dex.nlp.itn import number_fold
from dex.types import Intent, Step, StepKind

_GH = re.compile(
    r"(?<![\w.-])(?:www\.)?git\s*hub(?:\.com)?(?=$|['’]s\b|[\s/>])", re.I
)
_REPO = re.compile(r"[\w-]+/[\w.-]+", re.ASCII)
_PROJECT = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_. -]{0,79}")
_SECTIONS = {
    "license": "license",
    "licence": "license",
    "readme": "readme",
    "read me": "readme",
    "issue tracker": "issues",
    "issues": "issues",
    "issue": "issues",
    "pull requests": "pulls",
    "prs": "pulls",
    "pulls": "pulls",
    "releases": "releases",
    "latest release": "releases/latest",
    "release": "releases",
    "tags": "tags",
    "commits": "commits",
    "branches": "branches",
    "wiki": "wiki",
    "actions": "actions",
    "discussions": "discussions",
    "contributors": "graphs/contributors",
}
_ZEN = "zen-browser/desktop"
_PROJECTS = {
    "zen": _ZEN,
    "zen browser": _ZEN,
    "zenbrowser": _ZEN,
    "zam browser": _ZEN,
    "dex": "Peteryhs/Dex",
}
# Keep common requests usable with no API quota. These filenames and refs are verified.
_KNOWN_FILES = {
    (_ZEN, "license"): "dev/LICENSE",
    (_ZEN, "readme"): "dev/README.md",
}
_UNSAFE = re.compile(
    r"\b(?:delete|remove|log[ -]?out|sign[ -]?out|unsubscribe|destroy|"
    r"purchase|checkout|pay|submit)\b",
    re.I,
)


def _key(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


def _repo_from_url(url: str) -> str:
    if not url:
        return ""
    parsed = urlsplit(url)
    if parsed.netloc.lower() not in ("github.com", "www.github.com"):
        return ""
    parts = parsed.path.strip("/").split("/")
    root = "/".join(parts[:2])
    if parts[0].lower() in {"topics", "orgs", "users", "settings", "search", "features", "login"}:
        return ""
    return root if _REPO.fullmatch(root) and parts[1] not in (".", "..") else ""


def _section(text: str) -> str:
    text = re.sub(r"^(?:(?:like|the|its|their|repo|repository|project)\s+)+", "", text, flags=re.I)
    simple = re.sub(r" (?:page|section|tab|file)$", "", text.casefold())
    if simple in _SECTIONS:
        return _SECTIONS[simple]
    if m := re.fullmatch(
        r"(issues?|prs?|pull requests?)\s*(?:number\s*|#\s*)?([1-9]\d{0,9})", number_fold(simple)
    ):
        return ("issues/" if m[1].startswith("issue") else "pull/") + m[2]
    if text.lower().startswith("file "):
        text = text[5:].strip()
    elif text.lower().endswith(" file") and "." in text:
        text = text[:-5].strip()
    elif not re.fullmatch(r"(?:[\w.-]+/)*[\w.-]+\.[\w-]+", text):
        return ""
    if any(p in ("", ".", "..") for p in text.split("/")) or "\\" in text:
        raise ValueError("Use a relative GitHub file path.")
    return "file:" + text


def _parts(text: str) -> tuple[str, str]:
    """Split the project name from its section, retaining case in repository paths."""
    text = re.sub(r"^(?:the |on |for |of |repo |repository |project )+", "", text, flags=re.I)
    text = re.sub(r" (?:on|in|from|at|repo|repository|project)$", "", text, flags=re.I)
    prefix = re.fullmatch(r"(.+?) (?:of|for|in|on|from|at) (.+)", text, re.I)
    if prefix and (target := _section(prefix[1])):
        return prefix[2], target
    for space in re.finditer(" ", text):
        project = text[: space.start()]
        if target := _section(text[space.end() :]):
            return re.sub(r" (?:repo|repository|project)$", "", project, flags=re.I), target
    return text, ""


def github_url(repo: str, section: str) -> str:
    """Empty means metadata is needed to locate a file. Never substitute the home page."""
    if not _REPO.fullmatch(repo) or repo.split("/")[1] in (".", ".."):
        raise ValueError("Specify a GitHub repository as owner/repo.")
    base = f"https://github.com/{repo}"
    if not section:
        return base
    known = _KNOWN_FILES.get((repo.casefold(), section))
    if known:
        return f"{base}/blob/{known}"
    if section in ("license", "readme") or section.startswith("file:"):
        return ""
    return f"{base}/{section}"


def _known_repo(name: str, resolver: UrlResolver) -> tuple[str, str | None]:
    if _REPO.fullmatch(name):
        return name, None
    key = _key(name)
    for site in resolver.config.sites.values():
        if key in {_key(n) for n in (site.name, *site.aliases)}:
            if repo := _repo_from_url(site.url):
                return repo, site.context
    if key in _PROJECTS:
        return _PROJECTS[key], None
    words = key.split()
    found: dict[str, str] = {}
    rows = resolver.db.history_fts_search(words, 101, len(words), ["github.com"])
    if len(rows) > 100:
        raise ValueError("Too many GitHub history matches. Specify owner/repo.")
    for row in rows:
        repo = _repo_from_url(row.url)
        if repo and key in (_key(repo), _key(repo.split("/")[1])):
            found[repo.casefold()] = repo
    if len(found) > 1:
        raise ValueError("Several GitHub projects match. Specify owner/repo.")
    return next(iter(found.values()), ""), None


def _github(text: str, resolver: UrlResolver, active: str, in_span: bool) -> Step | None:
    # Interpret possessives here only, leaving literal text and regular URLs untouched.
    plain = re.sub(r"['’]s\b", "", text, flags=re.I)
    marker = _GH.search(plain)
    context = None
    if marker:
        left = plain[: marker.start()].strip()
        right = plain[marker.end() :].strip(" >")
        if left in ("https://", "http://", "www.", "https://www."):
            left = ""
        if right.startswith("/"):
            if left and left[-1] not in " /":
                left = re.sub(r" (?:on|of|for|from|in)(?: https?://)?$", "", left, flags=re.I)
            right = right[1:]
        left = re.sub(r" (?:on|in|at|from)$", "", left, flags=re.I)
        if not left and not right:
            return Step(StepKind.URL_OPEN, url="https://github.com/")
        # Leave desktop app names and the existing "GitHub to <query>" history
        # shortcut to the ordinary router, including its typo repair and trace.
        if not left and (right.casefold() == "desktop" or right.casefold().startswith("to ")):
            return None
        joined = " ".join((left + " " + right).replace(" > ", " ").split())
        if not joined or len(joined) > 350:
            raise ValueError("Specify a GitHub project and destination.")
        if (previous := _repo_from_url(active)) and (section := _section(joined)):
            name = previous
        elif left and right and (section := _section(left)):
            name = right
        elif left and right and (section := _section(right)):
            name = left
        else:
            name, section = _parts(joined)
        name = re.sub(r"^(?:the |of |for |on )+", "", name, flags=re.I)
        if name.casefold() in ("", "my", "the"):
            return None
        if _section(name) in _SECTIONS.values() and not section:
            raise ValueError("Name a GitHub project, for example ‘Zen Browser GitHub license’.")
        repo, context = _known_repo(name, resolver)
        if not repo and not _PROJECT.fullmatch(name):
            raise ValueError("Specify a GitHub repository as owner/repo and a file or section.")
    else:
        repo = _repo_from_url(active)
        if not repo:
            return None
        # A bare filename normally belongs to local file search. Restrict implicit
        # context to GitHub sections and explicit references to the preceding repo.
        plain = re.sub(r"^(?:now |and )+", "", plain, flags=re.I)
        section = _section(plain)
        if not section or (
            section.startswith("file:")
            and not (in_span or plain.lower().startswith(("its ", "their ")))
        ):
            return None
        name = repo
    step = Step(
        StepKind.URL_OPEN,
        url=github_url(repo, section) if repo else "",
        github_repo=repo,
        github_project="" if repo else name,
        github_target=section,
        context=context,
        needs_confirm=not repo,
    )
    if not step.url:
        step.tentative = True
    if _key(name) == "zam browser" and repo == _ZEN:
        step.warnings.append("Interpreted Zam Browser as Zen Browser.")
    return step


# For destinations with stable, public URL conventions no lookup is necessary.
_SHORTCUTS = {
    "github": {
        "notifications": "https://github.com/notifications",
        "pull requests": "https://github.com/pulls",
        "issues": "https://github.com/issues",
        "trending": "https://github.com/trending",
        "profile settings": "https://github.com/settings/profile",
    },
    "youtube": {
        "subscriptions": "https://www.youtube.com/feed/subscriptions",
        "watch later": "https://www.youtube.com/playlist?list=WL",
        "watch history": "https://www.youtube.com/feed/history",
    },
    "google drive": {
        "recent": "https://drive.google.com/drive/recent",
        "recent files": "https://drive.google.com/drive/recent",
        "shared with me": "https://drive.google.com/drive/shared-with-me",
        "starred": "https://drive.google.com/drive/starred",
    },
}


def _shortcut(text: str, resolver: UrlResolver) -> Step | None:
    value = re.sub(r"^(?:my |the )", "", text.casefold())
    value = re.sub(r"['’]s |\s*>\s*", " ", value)
    if m := re.fullmatch(r"(.+?) (?:on|from|in) (.+)", value):
        value = m[2] + " " + m[1]
    for site in resolver.config.sites.values():
        for alias in (site.name, *site.aliases):
            key = alias.casefold()
            if value == key:
                return None  # ordinary aliases retain their existing resolution and alternatives
            if site.links and value.startswith(key + " "):
                for label, path in site.links.items():
                    if value != key + " " + label.casefold():
                        continue
                    url = urljoin(site.url, path)
                    parts = urlsplit(url)
                    if (
                        parts.scheme not in ("https", "http")
                        or not parts.hostname
                        or parts.username is not None
                    ):
                        raise ValueError("Saved links must point to an HTTP or HTTPS page.")
                    return Step(StepKind.URL_OPEN, url=url, context=site.context)
    value = re.sub(r"^github\.com ", "github ", value)
    for key, links in _SHORTCUTS.items():
        if value.startswith(key + " "):
            if direct := links.get(value[len(key) + 1 :]):
                return Step(StepKind.URL_OPEN, url=direct)
    return None


def _site(text: str, resolver: UrlResolver) -> tuple[str, str | None] | None:
    key = _key(text)
    for site in resolver.config.sites.values():
        if key in {_key(n) for n in (site.name, *site.aliases)} and site.url:
            return site.url, site.context
    if url := literal_url(text):
        return url, None
    if not re.fullmatch(r"[\w-]+", text):
        return None
    hosts = {c.url for c in resolver.known_origins(text.casefold())}
    if len(hosts) == 1:
        return hosts.pop(), None
    return None


def _history_link(base: str, label: str, resolver: UrlResolver) -> str:
    """Only shortcut to a unique exact path or title under the requested site."""
    parsed = urlsplit(base)
    words = _key(label).split()
    candidates: set[str] = set()
    if parsed.query or parsed.fragment:
        return ""
    rows = resolver.db.history_fts_search(words, 101, len(words), [parsed.hostname or ""])
    if len(rows) > 100:
        return ""
    for row in rows:
        url = urlsplit(row.url)
        if (
            url.scheme != parsed.scheme
            or url.netloc.casefold() != parsed.netloc.casefold()
            or url.query
            or url.fragment
            or url.path.rstrip("/") == parsed.path.rstrip("/")
            or not url.path.startswith(parsed.path.rstrip("/") + "/")
            or not url.path
            or "\\" in row.url
            or _UNSAFE.search(unquote(url.path).replace("/", " "))
        ):
            continue
        title = re.split(r" [|—–-] ", row.title)[0]
        if _key(label) in (_key(title), _key(unquote(url.path.rstrip("/").split("/")[-1]))):
            candidates.add(row.url)
    return next(iter(candidates)) if len(candidates) == 1 else ""


def _links(text: str, resolver: UrlResolver) -> Step | None:
    if ">" in text:
        site, *labels = [s.strip() for s in text.split(">")]
    elif match := re.fullmatch(r"(.+?) (?:on|from) (.+)", text, re.I):
        site, labels = match[2], [match[1]]
    elif match := re.fullmatch(r"(.+?)['’]s (.+)", text, re.I):
        site, labels = match[1], [match[2]]
    else:
        return None
    resolved = _site(site, resolver)
    if not resolved:
        if ">" in text:
            raise ValueError("Start the route with a domain or a saved site name.")
        return None
    base, context = resolved
    parsed = urlsplit(base)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
        raise ValueError("Use an HTTP or HTTPS site without credentials.")
    labels[0] = re.sub(r"^the ", "", labels[0], flags=re.I)
    if len(labels) > 4 or any(not _key(s) or len(s) > 120 for s in labels):
        raise ValueError("Use one to four named website links.")
    if any(_UNSAFE.search(s) for s in labels):
        raise ValueError("This link may change an account or submit a transaction.")
    if len(labels) == 1 and (direct := _history_link(base, labels[0], resolver)):
        return Step(StepKind.URL_OPEN, url=direct, context=context)
    base = parsed._replace(path=parsed.path or "/", netloc=parsed.netloc.lower()).geturl()
    return Step(StepKind.URL_OPEN, url=base, context=context, web_links=labels)


def navigation(
    clause: str,
    resolver: UrlResolver,
    active_url: str = "",
    in_span: bool = False,
) -> Step | None:
    """Recognize scoped website requests before ordinary fuzzy and local file matching."""
    hit = match_verb(clause)
    if hit and hit[1] not in (Intent.OPEN, Intent.GOTO, Intent.REVEAL):
        return None
    text = hit[2] if hit else clause
    text = re.sub(
        r"^(?:i want to see|i['’]d like to see|can i see|view|see) +", "", text, flags=re.I
    )
    if not text:
        return None
    if ">" not in text and (url := literal_url(text)):
        if hit is None and text != clause:
            return Step(StepKind.URL_OPEN, url=url)
        return None
    # Remove speech pauses only before a repository filename, preserving its punctuation.
    if "," in text:
        marker = re.search(r" file ", text, re.I)
        end = marker.start() if marker else len(text)
        spoken = re.sub(r",\s+", " ", text[:end])
        if _GH.search(spoken):
            text = spoken + text[end:]
    if _GH.search(text):
        # An exact saved alias has priority over built-in destination rules.
        if any(
            text.casefold() in (n.casefold() for n in (site.name, *site.aliases))
            for site in resolver.config.sites.values()
        ):
            return None
    if " " in text or ">" in text:
        if shortcut := _shortcut(text, resolver):
            return shortcut
    if _GH.search(text) or active_url:
        if step := _github(text, resolver, active_url, in_span):
            return step
    if ">" in text or re.search(r"(?: (?:on|from) |['’]s )", text, re.I):
        return _links(text, resolver)
    if " " in text:
        first, rest = text.split(" ", 1)
        if literal_url(first):
            return _links(f"{first} > {rest}", resolver)
    return None
