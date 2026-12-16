# Go straight to a page

Press **Ctrl+Alt+Space**, type `Zen Browser GitHub license`, and press Enter.
Dex opens [the license file](https://github.com/zen-browser/desktop/blob/dev/LICENSE).
You can also say “Hey Dex, show me Zen Browser on GitHub” and then “show me its license
file” during the same [voice session](HEY_DEX.md). Dex uses the last project it opened.
It recognizes “Zam Browser” as Zen Browser and flags that interpretation.

## GitHub projects

| Try typing | Destination |
| --- | --- |
| `Zen Browser on GitHub` | The zen-browser/desktop repository |
| `Zen Browser GitHub latest release` | GitHub's latest release page for the project |
| `github python/cpython license` | The root license file on the default branch |
| `github Peteryhs/Dex file src/dex/main.py` | The exact file, preserving case |
| `github Peteryhs/Dex file pyproject.toml` | A matching filename, preferring the root |
| `github microsoft/vscode issue 42` | Issue 42 |
| `github python/cpython PR 123` | Pull request 123 |

You can also request the README, issues, pull requests, releases, tags, commits,
branches, wiki, discussions, contributors or Actions. Section and issue URLs open
directly. GitHub decides whether a particular section or number exists.

**Finding a project.** Use `owner/repo` for the most precise match. Dex also recognizes
saved site names pointing to GitHub projects, Zen Browser, Dex and exact repository
names from indexed browser history. For an unfamiliar name, Dex asks before sending
the project name to public GitHub search. It converts spaces to hyphens and requires
one exact name match in a complete result set. If a name is ambiguous, give the owner.

**Finding a file.** Zen's license and README have built-in links. For other file
lookups, executing a command sends the repository and any explicit nested path to
GitHub's public REST API without credentials. Dex checks the default branch, caches
up to eight file listings in memory for two minutes and stops on missing or ambiguous
matches. Use the exact path for large repositories or repeated filenames. Private
files need a full browser URL or a saved link and a signed-in browser session.

**Previewing.** Planning stays local. A preview can show the requested project and
filename before Dex knows the final URL. Neither of these commands makes a GitHub
lookup or opens a tab.

```powershell
uv run dex run "Zen Browser GitHub license" --dry-run
uv run dex run "github Peteryhs/Dex file src/dex/main.py" --dry-run
```

## Other websites

Try `my GitHub notifications`, `watch later on YouTube`, `YouTube subscriptions`,
`recent files on Google Drive` or `shared with me on Google Drive`. These built-in
shortcuts work without the extension. Sign in to the site to see your own content.

For a page you visit often, give it a name in [dex.toml](LOCAL_QUICKSTART.md#6-config).
For example, replace the sample site and path with your actual course URLs. If you
already have a `[sites.learn]` section, add just the links table. Omit `context` if
you don't use a School container.

```toml
[sites.learn]
url = "https://campus.example.edu/"
aliases = ["learn", "class portal"]
context = "School"

[sites.learn.links]
grades = "/courses/202/grades"
"course notes" = "/courses/202/resources#notes"
```

Restart Dex, then try `grades on Learn`, `class portal > Grades` or `Learn's course notes`.
Use a path beginning with `/` for a page on the same host or a full HTTPS address for
another site. Avoid saving credentials or short-lived sign-in links in your config.

## Follow visible links

For example, on a site with links named **Docs** and then **API**, type
`guide.example.org > Docs > API`. Replace the example domain and link names with
the ones you see. You can also use `manual on guide.example.org` for a single link.
Dex checks for a unique matching title or path in the site's indexed history for
single destinations. A recent history sync helps.

If no direct link is available, Dex needs the **0.3.0** extension. From the updated
project folder, run the following commands and reinstall your locally built
`dist/dex.xpi` in Zen using the [extension setup](LOCAL_QUICKSTART.md#2-install-the-extension-in-zen).

```powershell
uv run dex extension build
uv run dex restart
```

Dex follows up to four ordinary links in one tab. It matches visible link names,
ignores case and punctuation, and requires a unique destination on the same origin
(scheme, host and port). It skips buttons and forms and rejects download links,
known account-changing actions and links to other origins. Unexpected redirects,
missing links or a changed tab stop the route. The tab may remain at an intermediate
page. For pages behind a sign-in redirect or a menu that needs a click, save the
final address as a named link instead.
