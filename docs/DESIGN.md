# Dex design

Dex is an offline, non-generative desktop command router: one utterance in
(typed in a palette, or dictated through Hex), a deterministic plan out, executed
through OS / browser / agent adapters. No LLM. Embeddings are an optional
tie-breaker, never on the hot path.

Primary target is Windows (ARM64 and x64). macOS/Linux adapters are best-effort.

## Principles

1. **Lexical first.** Verb lexicon + RapidFuzz + SQLite FTS decide almost
   everything in well under 10 ms. The ONNX embedder loads only when lexical
   evidence is ambiguous, and unloads after 120 s idle. Dex works with no model
   installed at all.
2. **Destructive verbs are exact.** kill / close / restart only ever come from an
   exact lexicon match; never from fuzzy or semantic intent matching.
3. **Everything external is a `typing.Protocol`** (`adapters/base.py`). The engine
   is tested with fakes; real adapters import their OS/GUI libs lazily.
4. **Degrade, don't fail.** No extension connected -> open the URL through the
   browser executable and resolve "go to X" through history instead of clicking.
   No model -> lexical ranking only. No Hex -> type into the palette.
5. **Quiet daemon.** No polling loops. Everything blocks on I/O (socket select,
   Win32 message queue, Tk event loop). History re-sync is triggered by commands,
   not timers.
6. No utterance/semantic plan cache: parsing costs microseconds and resolution
   must reflect current state. (Deliberate deviation from the original spec.)

## Facts the design depends on (verified on the dev machine)

- Zen "profiles" in the user's sense are **Zen workspaces**, optionally bound to a
  Firefox **container** (`zen_workspaces(name, container_id)` in `places.sqlite`,
  container names in `containers.json`). There is usually one real Firefox
  profile. Zen pref `zen.workspaces.force-container-workspace` (default true)
  moves a tab opened in container N to the workspace bound to N. So a "context"
  = container, applied by the extension via `cookieStoreId: "firefox-container-N"`.
  WebExtensions cannot address workspaces directly; a workspace with no container
  cannot be targeted (warn, open normally).
- `places.sqlite` (+ `-wal`) can be copied while Zen runs (~15 ms for 31 MB).
  Zen-specific tables: `zen_pins(title,url,container_id,workspace_uuid,is_essential)`,
  `zen_workspaces(uuid,name,container_id,position)`. Plain Firefox lacks them -
  every Zen table is optional.
- Zen install: `%ProgramFiles%\Zen Browser\zen.exe`, data root `%APPDATA%\zen`
  (`installs.ini` `Default=` wins over `profiles.ini`).
- Zen accepts unsigned XPIs when `xpinstall.signatures.required=false`, provided
  the manifest carries an explicit gecko add-on id.
- Hex CLI (`hex` / `%APPDATA%\hex\bin\hex.com`): `hex dictation start`, then
  `hex dictation stop --print` prints the transcript. Exit 4 = no speech,
  3 = Hex not running.
- Hermes CLI: `hermes chat --query-file - -Q -c <name> --create-if-missing`
  reads one query from stdin, runs non-interactively, continues a named session.
- No tmux on Windows.
- Wheels exist for win-arm64 / CPython 3.12-3.14: onnxruntime, tokenizers,
  numpy, rapidfuzz, psutil, websockets.
- Model: `TaylorAI/bge-micro-v2`, revision `3edf6d7de0faa426b09780416fe61009f26ae589`,
  files `onnx/model_quantized.onnx`, `tokenizer.json`, `1_Pooling/config.json`.

## Pipeline

```
utterance
  -> nlp.itn.normalize          spoken numbers, punctuation, filler
  -> nlp.splitter.split         verb-anchored clauses, greedy payload sinks
  -> nlp.grammar.parse_clause   Intent + raw slots (exact verb lexicon)
  -> nlp.router.Router.plan     pronouns, target resolution, browser-span collapse
  -> engine.DexEngine.execute   adapters; stops at first failed step
```

### itn.normalize(text) -> str
- Collapse whitespace, strip leading wake/filler ("hey dex", "um", "uh", "please",
  "can you", "could you", "would you", "i want you to", "okay", "so"), strip
  trailing sentence punctuation. Case is preserved (payloads are passed verbatim);
  all matching is case-insensitive.
- Spoken numbers: a run of >= 2 number words becomes digits. Without scale words,
  groups concatenate ("one seventeen" -> 117, "one one seven" -> 117, "three oh
  five" -> 305, "twenty twenty six" -> 2026). With hundred/thousand it is
  arithmetic ("one hundred and seventeen" -> 117). A single number word is left
  alone ("open one note"); `number_fold()` (used by rankers on both sides) also
  folds single words.
- Filler is also stripped at the start of every clause after splitting.

### splitter.split(text) -> list[str]
- Separators: `,` `;` `and` `then` `and then` `after that` `next` `also` (and
  combinations like ", and then").
- **Verb-anchored**: a separator splits only when what follows starts with a
  known verb phrase. "open pull and push docs" does not split.
- **Greedy sinks**: once a clause starts with a sink verb (tell, ask, say, type,
  search for, search, google, look up) the rest of the utterance belongs to it.
  "tell it to pull and push, then open spotify" is one clause.

### grammar
`VERBS`: phrase -> (Intent, flags), longest phrase first, matched at clause start.

| Intent  | phrases | notes |
|---------|---------|-------|
| OPEN    | open, launch, start, run, bring up, pull up, show me | apps or sites |
| GOTO    | go to, navigate to, head to, visit, take me to, load | prefers page/site |
| FOCUS   | switch to, focus on, focus, jump to, go back to | |
| CLOSE   | close, quit, exit | graceful: `close()` posts WM_CLOSE (see Processes) |
| KILL    | force kill, force quit, force close, kill, terminate, end task | force=True iff phrase starts with "force" |
| RESTART | restart, relaunch, reboot | |
| TELL    | tell, ask | `tell <agent> to <payload>` / `tell <agent> that ...` / `tell <agent> <payload>` |
| CLICK   | click on, click, press, tap, select, hit | in-page |
| SEARCH  | search for, search, google, look up | web search URL |
| REVEAL  | reveal, find, show | file request shown in the file manager; "show me" stays OPEN |
| TYPE    | type, write, enter text, type in | `UI_TYPE(payload)`, verbatim; greedy sink except a trailing key chain |
| (keys)  | `press`/`hit` + key spec (CLICK verbs) | `UI_KEYS(combo)` when the target is a key spec |
| (alias) | whole-clause key aliases (`copy`, `paste`, `go back`, ...) | `UI_KEYS` on the current surface |
| (window)| `close this`, `minimize|maximize|restore [app]`, `snap [this|app] [to the] left|right` | `WINDOW(action, target)` |
| SYSTEM  | whole-clause patterns, checked before verb parsing (below) | status, storage, audio, brightness, lock, media keys |

Verbs match only when followed by whitespace or the end of the clause, so
`google.com` is not the `google` verb.

System patterns (case-insensitive, after normalize; `N percent` is normalized to `N%`,
number words folded). They are also splitter verbs ("open spotify and pause" splits)
but never greedy sinks:
- lock: `lock`, `lock (the|my) (screen|computer|pc|laptop|device)`, `lock it`
- volume set: `[set|turn|put] [the|my] volume [to|at] N[%| percent]` (clamped 0-100)
- volume step: `volume up|down [by N]`, `turn (it|the volume) up|down`, `louder`/`quieter`
  (default step 10)
- `mute` and `unmute` set an explicit state. Only `toggle mute` inverts it.
- `brightness` accepts the same level and step syntax as volume, plus `brighter` and `dimmer`.
- Questions such as `what's my volume?`, `check brightness` and `how much storage is left?`
  match read-only actions in `nlp/system.py`. A drive letter can follow `on`.
- media: `pause|play|resume|play pause` (only as the whole clause) -> play_pause;
  `next [track|song]`, `skip [track|song]` -> next; `previous [track|song]`,
  `last (track|song)`, `go back a (track|song)` -> previous

No verb: implicit OPEN (`implicit=True`) - "gemini" alone opens Gemini. Implicit
open is strict: it may only resolve to a config alias, a remembered choice, an app
scoring >= 95, or a site from source alias/pin/bookmark/origin scoring >= 95. Never
history (fuzzy or hybrid) and never a novel URL; otherwise error "didn't understand".
Unknown leading verb + embedder available: nearest verb phrase by cosine
(>= 0.75), restricted to OPEN/GOTO/FOCUS/SEARCH. Never destructive intents.

Target slot cleanup (not payloads): strip articles, possessive `'s`, trailing
"page|website|site|app|tab|window", leading "the|my|a".

### router
`Router.plan(utterance, session) -> Plan`. Pure w.r.t. side effects: reads the
DB and adapters' read-only views only.

Pronouns (it, that, them, there) resolve to `session.active_target`.

File requests (OPEN and REVEAL, never implicit open, checked before literal domains):
a target is a file request when it
- ends with `(from|in|inside|under) [my|the] <known folder> [folder|directory]` (search
  only that folder; the rest is the query),
- contains a kind word (`file`, `document`/`doc`, `pdf`, `spreadsheet`, `presentation`/
  `slides`, `image`/`photo`/`picture`/`screenshot`, `video`, `folder`), removed from the
  query and mapped to an extension set (`file` = any, `folder` = directories only), or
- has a literal file extension token (`resume.pdf`).
`latest|newest|most recent|last|recent` set a recency flag: results are ordered by mtime,
and with an otherwise empty query the newest file of that kind/folder wins. A target equal
to a known folder ("open downloads", "open my documents folder") becomes `FOLDER_OPEN`,
unless a config app/site alias or an installed app has that exact name. A file request
never falls back to URL/history/novel: no hit -> error "no file matching 'x' in Downloads".
The plan carries the concrete path (planning does the search) and the other hits as
`alternatives`.

Literal domains/URLs: an OPEN/GOTO target (after cleanup) that looks like
`[https://]label(.label)+[:port][/path]` with an alphabetic TLD of 2+ characters (not a
common file extension) opens directly (`https://` prepended), without confirmation,
ahead of apps and history. ITN turns " dot com/ca/org/net/io/dev/ai/app" between word
characters into ".com" etc.; "slash" is left alone.

OPEN/FOCUS target resolution, in order:
1. Config aliases (`[apps.*]`, `[sites.*]`, `[agents.*]`, each with `aliases`):
   normalized exact match.
2. Remembered choice (`choices` table) for this exact normalized query.
3. App match (installed-app index + running processes), RapidFuzz on names.
4. Site match (`UrlResolver`).
OPEN on an agent -> `AGENT_OPEN` (focus its window; if none, launch the agent's `app`
through the AppAdapter; fail when no app is configured). FOCUS on an agent ->
`AGENT_FOCUS` (a missing window is only a warning, so a following "tell it ..." still
sends).
Pick: app score >= 95 -> app (unless inside a browser span); else confident site;
else app >= 88; else, for OPEN only, novel-URL action. Exception: outside a browser
span, a site candidate from an alias, pin or bookmark scoring >= 95 beats an app that
comes only from the installed-app index (a config `[apps.*]` alias is matched earlier
and a currently running app still wins). The losing option goes into `alternatives`,
which the palette can offer.

Browser span: starts at a step targeting the browser app or a site, continues
while steps are OPEN/GOTO/CLICK, and exists only within one utterance. Nothing carries
across utterances for OPEN/GOTO resolution: a leading "go to X" is ordinary
site-then-app resolution (`URL_OPEN`). Across utterances only CLICK uses the session
(last tab) and pronouns use `active_target`. Inside a span:
- OPEN/GOTO targets prefer sites over apps.
- `[OPEN browser-app][OPEN site]` collapses to the site step (the browser adapter
  launches the browser itself). The site's context back-propagates to the
  collapsed browser step, i.e. the launch happens in that context.
- GOTO/CLICK after a site step becomes `PAGE_GOTO` / `PAGE_CLICK` on that tab.
  `PAGE_GOTO` at execution: poll snapshot+rank until a node is accepted or
  timeout; on timeout or no extension, fall back to `UrlResolver` (same-host
  candidates first). `PAGE_CLICK` has no URL fallback.
GOTO outside a span: site, then app.

Site context: alias `context` > Zen pin's container > none. Context name ->
container via workspace name, then container name (case-insensitive).

### Step kinds (types.py)
`APP_OPEN(app)`, `APP_FOCUS(name)`, `URL_OPEN(url, context, novel, needs_confirm)`,
`PAGE_GOTO(query, fallback_host)`, `PAGE_CLICK(query)`, `PROC_KILL(name, force)`,
`PROC_CLOSE(name)`, `PROC_RESTART(name)`, `FILE_OPEN(path)`, `FILE_REVEAL(path)`,
`FOLDER_OPEN(path)`, `AGENT_OPEN(agent)`, `AGENT_FOCUS(agent)`,
`AGENT_SEND(agent, payload)`, `SYSTEM(action, value | name)` (the numeric level or delta
in `value`, a media key or drive letter in `name`), `UI_TYPE(payload)`,
`UI_KEYS(combo)`, `UI_CLICK(query)`, `WINDOW(action, name)`. `PROC_KILL` / `PROC_RESTART` carry
an optional `pid` (set for "kill this", addressed through `kill_pid` / `restart_pid`).
`Plan(utterance, normalized, steps, errors, trace)`; `StepResult(ok, detail, warning)`;
`RunResult(plan, results, ok, ms, needs_confirm, log_id)`. All JSON-serializable
(`to_dict()`).

## Resolution components

### UrlResolver (adapters/url_resolver.py)
`resolve(query, host_hint=None) -> list[UrlCandidate(url, title, score, source, context)]`
0. site constraint (before everything but the alias): with >= 2 non-stopword tokens
   ("on/in/from/at/to" count as stopwords) where one token T equals the registrable
   label (label left of the public suffix; 2-label suffix for `co.uk`-style) of a host in
   `origins`, search history restricted to those hosts for the REMAINING tokens (all
   must be covered, digit-lock applies; score as in step 4, ties by frecency then shorter
   URL). If anything qualifies that is the answer (lexical only, never the embedder);
   otherwise continue unconstrained. Pin/bookmark/origin hits for the bare site do not
   short-circuit it.
1. alias exact -> score 100.
2. pins/bookmarks: title WRatio >= 85, or query equals a host label.
3. origins: for 1-2 token queries, token equals a label of the host
   ("gemini" -> gemini.google.com, "learn" -> learn.uwaterloo.ca); rank by origin
   frecency; https preferred.
4. history. First typo repair: each non-stopword token of length >= 4 with no FTS hit
   (exact or prefix) is replaced by the closest term in the `history_vocab`
   (`fts5vocab`) table with Damerau-Levenshtein normalized similarity >= 0.8 (ties:
   higher doc count); the candidate carries the note `read 'x' as 'y'`, which the
   router surfaces as a step warning. Candidates are de-duplicated: one per URL without `#fragment` (the
   fragment-less URL if present, else the most frecent), then one per identical
   (host, title) keeping the most frecent.
   *Lexical*: FTS5 (prefix match, bm25, top 200, rows must contain at least
   ceil(0.6 * n) of the n non-stopword query tokens) then rerank:
   `0.55*token_set_ratio(query, title + url words) + 0.25*coverage + 0.20*frecency_norm`,
   times 0.3 if digit-lock fails (every number in the query must appear as a whole
   token in title/url). Accept when coverage of non-stopword query tokens >= 0.6
   and fuzzy >= 70. If FTS returns nothing, RapidFuzz over the 5000 highest
   frecency titles. Order: `(-round(score, 1), -title_coverage, len(url))`, where
   title_coverage counts query tokens found as whole tokens in the title only.
5. Regimes. `best_cov` is the highest coverage among accepted lexical candidates.
   - Decisive (`best_cov == 1.0`) or no embedder: lexical result only; the embedder is
     never touched.
   - Weak (`best_cov < 1.0` or nothing accepted) with an embedder: recall pool = FTS
     OR of the tokens, bm25 order, top 40, de-duplicated, digit-lock mandatory. Embed
     the query and `"{title} {url words}"[:200]` per candidate (one batched call);
     `final = 0.5 * lexical_score + 50 * cosine`. Accept only if cosine >= 0.75 AND
     coverage >= 0.5 AND digit-lock holds; order by `final`. If none is accepted, fall
     back to the lexical result, then to step 6.
   Alias/pin/bookmark hits scoring >= 95 skip the history stage entirely.
6. Nothing accepted: novel URL from `urls.novel_template`
   (default `https://duckduckgo.com/?q=!ducky+{query}`), `needs_confirm` from
   `urls.confirm_novel` (default true). Only network-touching path.

### ax_ranker.rank(query, nodes, embedder=None) -> list[Ranked(node, score, lexical)]
- Names folded with `number_fold` + casefold.
- Lexical: WRatio. Coverage: fraction of query tokens present as whole tokens.
- Digit-lock: query numbers must appear as whole tokens in the node name, else
  lexical x 0.3 ("math 117" must not click "MATH 115").
- RRF (k=60) over lexical rank and coverage rank; cosine rank joins only when the
  top lexical is < 90 or its margin over #2 is < 8, and an embedder exists.
  Embedding is done in batches of 16.
- Accept: best lexical >= 80 with digit-lock satisfied, or cosine >= 0.6 with
  digit-lock satisfied. Ties: links/buttons first, then in-viewport, then DOM order.

### Embedder (nlp/embeddings.py)
`OnnxEmbedder(model_dir)`: session created on first use with
`enable_cpu_mem_arena=False`, `enable_mem_pattern=False`, `intra_op_num_threads=2`,
`inter_op_num_threads=1`; tokenizer truncation 64; batch 16; pooling per the
model's `1_Pooling/config.json`; L2-normalized float32. A `threading.Timer`
drops session + tokenizer after `idle_unload_s` (120). numpy/onnxruntime/tokenizers
are imported inside the loader only. `load_embedder(config)` returns `None` when
the model dir or packages are missing.

## Storage (storage/db.py) - one SQLite file, WAL
- `meta(key, value)`
- `history(id, url, title, host, frecency, kind)` kind in `page|bookmark|pin`, plus
  `history_fts` (fts5, unicode61, `prefix='2 3'`) over title + url words
- `origins(host, prefix, frecency)`
- `contexts(name, kind, container_id)` kind in `workspace|container`
- `pins(url, title, container_id, workspace)`
- `apps(name, app_id, source)`
- `choices(query, kind, value, count, ts)`
- `log(ts, utterance, plan_json, ok, ms, results_json, trace_json)` (capped at 2000 rows;
  `plan_json` has no trace; older DBs are migrated with `ALTER TABLE`)
- `feedback(ts, log_id, rating good|bad, note, utterance, normalized, plan_json,
  results_json, trace_json, version)`: a denormalized copy so ratings survive the log cap;
  rating the same run again replaces the row. `version` = package version + short git sha
  read from `.git` (no subprocess).

`storage/zen_discovery.py`: locate data root + profile (config override >
installs.ini > profiles.ini Default=1), `snapshot_places()` (copy main + `-wal`
to a temp dir, 3 retries, always cleaned up), `sync(db)` (full rebuild of
history/origins/contexts/pins in one transaction; top `history.max_rows`=30000 by
frecency, `hidden=0`). Staleness = source mtime changed since last sync and last
sync older than `history.min_sync_interval_s` (600). Synced on daemon start and,
when stale, in the background after a command completes.

## Adapters (adapters/base.py Protocols)
- `ProcessAdapter`: `find(name) -> list[ProcInfo]`, `kill(name, force) -> ProcResult`,
  `close(name) -> ProcResult`, `restart(name) -> ProcResult`.
- `UiAdapter`: `foreground() -> WindowRef | None`, `focus(win) -> bool`,
  `wait_window(process, title, timeout)`, `ready_for_text(win, timeout)`, `type_text(text)`,
  `send_keys(combo)`, `snapshot(win) -> list[AxNode]`, `click(win, node_id) -> bool`,
  `window_op(win, action)`, `is_elevated(win)`.
- `ProcessAdapter` additionally has `kill_pid(pid, force)` and `restart_pid(pid)` (same
  protected-process and own-process checks).
- `FileAdapter`: `search(query, folder, kinds, recent=False) -> list[FileHit]`,
  `open(path)`, `reveal(path)`, `folder_path(name) -> Path | None`.
- `AppAdapter`: `list_apps()`, `launch(app)`, `focus(name) -> bool`, `running_names()`.
- `BrowserAdapter` (async): `connected`, `open_url(url, context) -> OpenResult`,
  `snapshot(tab_id)`, `click(tab_id, node_id)`.
- `AgentAdapter`: `focus() -> bool`, `send(payload) -> AgentResult`.
- `DictationAdapter`: `start()`, `stop() -> str | None`, `cancel()`.
- `SystemAdapter` methods return `ProcResult`. The engine runs them on a worker thread.

### System

`adapters/system_info.py` uses psutil for storage, battery, memory, CPU and uptime on
supported platforms. CPU usage is sampled over 100 ms. A partial system summary preserves
the available readings when a sensor fails.

On Windows, `adapters/system_win.py` handles locking and media keys through user32.
`adapters/hardware_win.py` uses pycaw to read and change the default Core Audio endpoint
and reports the resulting level and mute state. A bounded Windows PowerShell CIM call
reads and optionally sets the active internal panel through WMI. Only integer levels and
deltas enter that script. Other platforms report unsupported hardware controls.

### Files (files.py, adapters/files_os.py)
Known folders: downloads, documents, desktop, pictures, videos, music, home, with
synonyms (download, docs, my documents, photos, movies). Windows resolves them with
`SHGetKnownFolderPath` (so OneDrive-redirected Documents/Desktop work), falling back to
`~/<Name>`. Config `[folders.<name>] path, aliases` adds or overrides folders.
Search is on demand, without an index: a breadth-first `os.scandir` walk of the chosen
folder or of `[files] roots`, bounded by `max_depth` (4) and `max_entries` (20000), skipping
dot/hidden entries and the `skip` names. Name stems are tokenized on non-alphanumerics and
camelCase. Every query token must be accounted for by a name token (equal, a prefix of >= 3
characters, or `fuzz.ratio >= 85`); numbers must match whole tokens. Score = 100 - 5 per
extra name token (max 4); order = `(-score, -mtime)`, or `-mtime` with the recency flag.
Open: `os.startfile` / `open` / `xdg-open`. Reveal: `explorer.exe /select,<path>` /
`open -R` / open the parent directory.

### Processes (adapters/os_apps.py, psutil)
Target resolution, in order (first rule that matches wins):
1. config `apps.<x>.process`; 2. exact process stem (case-insensitive, `.exe` dropped);
3. visible window title: the whole normalized title, or one segment of the title split on
   " - ", an en dash, an em dash or " | ", equals the target ("Untitled - Notepad" matches
   "notepad"; Task Manager's `Taskmgr.exe` matches "task manager"). Matches spanning several
   distinct program stems prefer whole-title matches; anything still ambiguous fails with
   "ambiguous: a, b" (never several different programs);
4. installed app name whose `app_id` is an existing `.exe` -> that stem;
5. fuzzy `fuzz.ratio >= 90` on stems.
Kill acts on the whole matching set, children first;
`force` -> `kill()`, else `terminate()` then `kill()` after 3 s. `psutil.AccessDenied`
reports "<name> is running as administrator; Dex can't end it unless it is started
elevated". CLOSE is different: when the matched processes own visible top-level
windows, post `WM_CLOSE` to each and wait up to 3 s; exited -> "closed <name>", still
running -> ok with "asked <name> to close (it may be waiting on a prompt)", never
escalating. With no windows it falls back to terminate-then-kill. Never touches
Dex's own process or ancestors, PID 0/4, or the protected list (csrss, wininit,
winlogon, lsass, services, smss, svchost, dwm, explorer, system, registry, init,
systemd, launchd, kernel_task, windowserver, loginwindow). Restart: remember exe
+ args + cwd of the root process, kill, relaunch through the app index when the
app is known, else the remembered exe. Not running -> just launch.

### Apps
Windows: index from `Get-StartApps` (one PowerShell call, stored in `apps`,
refreshed when older than 24 h or on a miss); launch: if the AppID is an existing
file path, start it detached; otherwise `os.startfile("shell:AppsFolder\<AppID>")`
(ShellExecute; `explorer.exe shell:AppsFolder\<AppID>` silently does nothing for custom
AUMIDs). Every launched process gets a scrubbed environment (`ELECTRON_RUN_AS_NODE`,
`ELECTRON_NO_ATTACH_CONSOLE`, `CHROME_CRASHPAD_PIPE_NAME`, `VSCODE_*` removed), and
`dex` removes them from its own environment at startup. When an app counts as running
but `focus()` fails (tray-only), the engine launches it instead; focus via user32 (`EnumWindows`, match
process stem then title, restore if minimized, `SetForegroundWindow` with the
ALT-key workaround). After launch, Windows checks for a matching window for up to
three seconds and stops if the foreground changes. macOS: `open -a`, `osascript ... activate`. Linux:
`gtk-launch` / `wmctrl -a`. Non-Windows paths are untested.

### Browser (adapters/browser.py)
`Bridge`: WebSocket server on `127.0.0.1:<port>` (default 17321). First frame must
be `{"type":"hello","role":"extension"|"client","token":...}` within 3 s; token
compared with `hmac.compare_digest`; connections with an http(s) `Origin` are
refused. One extension connection (newest wins). JSON RPC per
`schemas/ws_protocol.json`: request `{id, method, params}`, response
`{id, result}` or `{id, error:{code,message}}`, default timeout 5 s.
`client` role lets `dex run` forward to the daemon: `dex.run`, `dex.status`,
`dex.palette`.

`ZenBrowser.open_url(url, context)`:
- extension connected: `tabs.open {url, cookieStoreId?, reuse:true}`, then OS-focus
  the browser window.
- not connected, browser not running: start the browser, wait up to
  `browser.connect_wait_s` (12) for the extension, then as above; if it never
  connects, `zen.exe --new-tab <url>` + warning.
- not connected, browser running: `zen.exe --new-tab <url>` + warning that
  context was ignored.

Extension RPC: `tabs.open`, `tabs.activate`, `tabs.get`, `page.snapshot`,
`page.click`, `page.follow`, `containers.list`, `ping`.

[Deep links](DEEP_LINKS.md) are planned locally before general file matching. Public
GitHub file resolution runs at execution time. Extension 0.3.0 adds `page.follow`
for one visible anchor in a specified tab. The handler checks the source address,
same-origin destination and resulting tab URL at each hop.

### Extension (extension/, MV2, persistent, gecko id `dex@local`)
- `handler.js`: `createHandler(browserApi)` -> `handle(method, params)`. No
  globals; usable from Node (`module.exports`) and the background page.
- `background.js`: reads `config.json` (written by `dex extension build`: port +
  token), connects, sends hello, dispatches to the handler, reconnects with
  backoff (1 s -> 10 s).
- `content.js`: injected on demand. `snapshot`: visible interactive elements
  (a[href], button, input, select, textarea, summary, [role=button|link|tab|
  menuitem|option|checkbox|radio|switch], [onclick], [tabindex>=0]) walking
  **open shadow roots recursively** (D2L course tiles live in nested shadow DOM);
  accessible name from aria-label, aria-labelledby, text, title, alt, value,
  placeholder; max 500 nodes, viewport first. `click(nodeId)`: scrollIntoView +
  click, valid for the latest snapshot only.
- `dex extension build` writes `extension/config.json` and zips `dist/dex.xpi`.

### Hex

After voice setup, `adapters/hex_speech.py` reads the running application's local
API discovery file and selected transcription settings. Dex sends PCM audio wrapped
as WAV to the authenticated loopback service. See [voice setup](HEY_DEX.md).

The legacy `adapters/hex_bridge.py` shortcut works without Dex microphone support.
`start()` -> `hex dictation start`; `stop()` -> `hex dictation stop --print`; `cancel()`;
`ensure_running()` -> `hex start` (20 s timeout); `last_dictation()` -> `hex history --limit 1
--json` parsed to `(final_text, age_s)` for a newest entry of `kind: "dictation"`, else None
(empty history, bad JSON, non-zero exit). Facts the voice flow is built on: on Windows Hex has no
automatic end-of-speech for CLI-started dictation (`start` locks the recording until `stop` /
`cancel`), `hex record` can't open the microphone while Hex runs, and there are no levels, so
auto-end is push-to-talk on Dex's side (see Voice). Hex's own dictation shortcut pastes into
whatever entry has the focus; the palette recognises that (see Voice, point 4).

### Voice (voice.py, ui/badge.py)
`VoiceSession` is a state machine, `idle -> starting -> listening_hold | listening_locked ->
transcribing -> idle`, with Hex, the key-state getter, the clock and the callbacks injected; the
daemon only wires it.
1. **Hold to talk** on the voice hotkey (`ctrl+alt+d`). Press: the origin window is captured,
   `hex.start()` runs on a worker and a watcher thread starts polling `GetAsyncKeyState` of the
   hotkey's non-modifier key every 25 ms (it exists only while a dictation is active; non-Windows
   has no hold support, toggle only). Released after `voice.hold_ms` (350) or more: stop,
   transcribe, run. Released earlier (a tap, judged by when the key went up, not when Hex
   finished starting): the recording stays locked and the next press stops, transcribes and runs.
   With Dex audio capture, a tap ends on trailing silence or cancels after
   `voice.idle_s` seconds without speech. A hold still runs on release. The hard
   cap is `voice.max_s`. See [Hey Dex](HEY_DEX.md) for Hex API v2 and Whisper selection. Esc in the palette or the palette hotkey
   while listening cancels (`hex dictation cancel`). If `start()` fails with "Hex isn't running"
   and `voice.auto_start_hex`, `hex start` runs once and the start is retried once; other errors
   show on the badge. Presses while starting or transcribing are ignored.
2. **No focus steal.** The palette is not shown while recording, so the origin keeps the focus
   ("type ..." / "close this" still mean that window) and Hex's HUD stays put. A `Badge`
   (one non-activating, always-on-top toplevel: `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW`) shows
   `listening... release to run`, `listening... press again to run` (locked), `transcribing...`,
   result flashes, and the workflow-recording text.
3. **After the transcript** it runs straight away with the captured origin, without showing the
   palette. On success the badge wraps up to 240 characters and stays visible for
   5 s for system commands or 2.5 s otherwise. A second line can show the transcript. The next summon offers rating buttons. Needs
   confirmation, a workflow question, a failure or "didn't understand": the palette opens
   focused with the transcript in the entry and the result or prompt shown. No speech: the badge
   says "no speech heard" for 1.2 s. Badge timers are one-shot `after` calls.
4. **Hex's own paste.** When the palette entry goes from empty to 3+ characters in one change and
   `voice.submit_hex_paste` is on, a worker thread asks `hex history --limit 1 --json`; if the
   newest dictation's text equals the entry and it is at most 5 s old, the palette submits
   (checked once per paste, never on the UI thread; a manual paste or typing is untouched).

### Agents (adapters/agent_bridge.py)
`[agents.<name>]`: `aliases`, `window` (title/process to focus), `app` (Start-menu app
launched by "open <agent>" when no window exists), `strategies` (ordered), `command`,
`cwd`, `session`. Hermes defaults: `window = "Hermes"`, `app = "Hermes"`.
- `cli` (default): spawn `command` detached with the payload on stdin, output to
  `<data>/logs/<agent>-<ts>.log`; returns once spawned.
  Hermes default: `hermes chat --query-file - -Q -c dex --create-if-missing`.
- `tmux`: `tmux send-keys -t <target> -l <payload>` then Enter (when tmux exists).
- `window_paste` (opt-in): focus window, clipboard paste, Enter. Windows only.

## Surfaces and input
In-app input (typing, key presses, clicking inside a native app, window management) acts on
a *surface*: a window.
- **Origin**: the window that was in the foreground when the user summoned Dex. The daemon
  captures it in the hotkey callback (palette and voice) before the palette takes focus,
  ignoring Dex's own windows, and passes it to `engine.run(..., origin=WindowRef)`.
  `dex run` from a terminal passes none; `--here` uses the current foreground window. The
  origin is per run and never persisted across runs.
- **Surface** during a run starts as the origin. APP_OPEN / APP_FOCUS / AGENT_OPEN /
  AGENT_FOCUS make it that app's window (after a launch, wait up to `input.window_wait_s`
  for a visible window of the process/title to appear and take the foreground; the wait only
  happens when an input step follows). URL_OPEN makes it the browser window. With no origin,
  a page opened by an earlier run makes the browser the surface for CLICK.
- Before every input step the engine runs `ui.focus(surface)` and verifies the foreground
  window, retrying up to 500 ms; failure -> "couldn't bring <title> to the front". The palette
  hides itself (`engine.on_input_start`) before the first input step. Elevated targets fail
  with "<title> is running as administrator; Dex can't send input to it". `[input] enabled =
  false` makes every UI step fail with "in-app input is disabled in dex.toml".
- Pronouns: `this`, `here`, `this window`, `this app`, `current window`, `active window` mean
  the origin; `it`/`that` mean the session's active target, else the origin. With neither,
  planning fails with "nothing is focused: open or switch to an app first".
- TYPE: the payload is verbatim (only the sentence period is dropped). Typing is a greedy sink
  except before a trailing chain of `(,|and|then) press|hit <key spec>` clauses and a final
  `(,|and|then) send|submit [it]` (= Enter), which are split off as separate clauses. "type pull
  and push the branch" stays one payload. After a launch in the same run `ready_for_text` waits
  up to `input.type_ready_s` (1 s when the app was already running); on timeout the text is
  typed anyway with the warning "typed before <app> reported a focused text field".
- Key specs: a named key alone (`enter`, `escape`, `tab`, `page down`, arrows, `f5` ...) or
  modifiers + key in any of "ctrl+k", "ctrl k", "control k", "control shift p", "alt f4",
  "windows d" ("f five" folds to f5). A bare letter/digit is not a key spec, so "press k" is a
  click. Key aliases are whole-clause commands (`copy`, `paste`, `cut`, `undo`, `redo`, `select
  all`, `save`, `new tab`, `close tab`, `reopen tab`, `next tab`, `previous tab`, `reload`,
  `refresh`, `go back`, `go forward`, `zoom in`, `zoom out`, `fullscreen`, `scroll down|up`,
  `scroll to top|bottom`, `send`, `submit`; an optional trailing "this/it/that") extendable
  with `[keys] "phrase" = "combo"` in dex.toml. They never shadow "go back to X" or targets
  like "save the report".
- CLICK `<name>`: inside a browser span with the extension connected it is `PAGE_CLICK`;
  otherwise `UI_CLICK` on the surface. When the surface is the browser and the extension is
  connected, the page is tried first and the UI tree second (browser chrome such as "Back").
  Ranking reuses `ax_ranker` (digit-lock, two-consecutive-snapshot settle) with timeout
  `input.click_wait_s`. `click <name> in|on <target>` focuses the target first when it is an
  exact alias or a running app's exact name.
- WINDOW: `close this|it|the window` posts WM_CLOSE to the surface window (it is not a
  process kill); `minimize|maximize|restore [app]`; `snap|move|put [this|app] [to the]
  left|right [side|half]`. `kill this`, `force kill this` and `restart this` address the
  origin's process by pid.

### UI Automation (adapters/ui_win.py)
Windows only; `comtypes` is imported lazily on the first snapshot, click or ready check, so
COM is not loaded at startup (a test asserts `comtypes` is absent after `import dex.main`
and after planning). All COM objects live on one
dedicated worker thread (`CoInitialize`, then a request queue); the engine reaches it through
`asyncio.to_thread`.
- `snapshot(win)`: `ElementFromHandle(hwnd).FindAllBuildCache(TreeScope_Descendants,
  ControlView AND IsOffscreen=False, cache[Name, ControlType, IsOffscreen, IsEnabled,
  BoundingRectangle])`. Only named, enabled, on-screen elements are kept, mapped to roles
  (button, link, menuitem, tab, textbox, listitem, checkbox, radio, combobox, treeitem; plain
  text only if it supports Invoke), capped at 800, with ids `u<index>` valid for the latest
  snapshot of that window.
- `click`: InvokePattern, SelectionItem.Select, Toggle, ExpandCollapse.Expand,
  LegacyIAccessible.DoDefaultAction in that order; otherwise `SetFocus` and a real left click
  at the centre of the bounding rectangle (absolute `SendInput`, cursor restored). A stale
  element returns False without side effects.
- `type_text`: `SendInput` with `KEYEVENTF_UNICODE` per UTF-16 unit, one call per <= 64
  characters, newline = Enter; over 500 characters it pastes through the clipboard and
  restores it. Held Ctrl/Alt/Shift/Win keys (the hotkey may still be down) are waited out for
  up to 300 ms first. `send_keys`: virtual keys, modifiers down, key down/up, modifiers up.
- `ready_for_text`: polls `GetFocusedElement` every 100 ms until it is an Edit, Document or
  ComboBox. `is_elevated`: the target process token is elevated and ours is not (or the
  process cannot be opened at all).

## Preview and choices
`engine.preview(utterance, origin) -> Preview` is the palette's live plan: sync, cheap
(well under 5 ms) and side-effect free. It plans with `preview=True`, which means: the
embedder is never called (the unknown-verb fallback is skipped; in the weak-history regime
the best lexical candidate, or the novel/search step, is returned with `tentative=True`);
nothing is written (no log row, no choice or feedback writes, stale choices are only ignored,
not deleted); the app index is read from the cache (`cached_apps()`) and never refreshed
through PowerShell. `Preview(steps, errors, alternatives, alt_clause, needs_confirm, alt_key)`
where each `PreviewStep(text, kind, tentative, warning)` text comes from
`ui/format.py: describe(step)` (also used by the status line and `dex run`), e.g.
`open learn.uwaterloo.ca/d2l/home [School]`, `click "math 117"`, `press Ctrl+Enter`,
`force kill spotify`, `open resume.html (Downloads\Documents)`, `volume 50%`,
`tell hermes: "push the code to github"`, `search the web for "quarterly llama benchmarks"`.
`OsFiles` keeps each folder listing for 10 s (expiry is checked on the next call), so a preview
per keystroke does not re-walk the disk.

`Step.alternatives` is a list of `Alternative(kind app|url|file, value, label, detail, chosen,
remembered)`; the default pick comes first with `chosen=True`. The preview's `alternatives`
and `alt_clause` are those of the first step with more than one option (at most 5), and
`alt_key` is the normalized target query. Labels: app = name / "app"; url = title or host /
host+path cut at 60 characters; file = basename / parent folder relative to the home folder.

Choices (learning groundwork): `engine.run(..., picks)` takes `{alt_key: "app:<name>" |
"url:<url>" | "file:<path>"}`. Resolution order is config alias > pick > stored choice (the
`choices` table, kind `target`, keyed by the same normalized query) > normal resolution. A
pick or choice whose target no longer exists (app not installed, file missing) is ignored, and
a stale stored choice is deleted by real plans. After a run, every picked step that succeeded
is stored with `set_choice` (count + 1); failed steps store nothing. The trace rule is `pick` or
`choice`, and the matching alternative is marked `chosen` (and `remembered` for a stored one).
RPC: `dex.run {picks}`, `dex.preview {utterance, origin?}`, `dex.choices {action list|forget|clear,
query?}`. CLI: `dex choices list [--json]`, `dex choices forget "<query>"`, `dex choices clear
--yes`.

## Learning
Dex learns from use with two cheap layers: remembered choices that behave like an adaptive
address-bar history, and implicit signals recorded after each run. No model, no embedder,
nothing on a timer: every rule below is evaluated when the engine is next called.

**Choice strength.** `choices` has one row per (query, kind, value) with `strength`, `ts`
(last update), `picks` and `origin` (pick / rating / rephrase). Effective strength is
`strength * 0.975 ** days_since(ts)`, computed on read. Reinforce: `strength = effective * 0.9 +
1` (asymptote 10), `ts = now`, `picks += 1`. Weaken: `strength = effective * 0.5`. Rows whose
effective strength is below 0.1 are ignored and deleted lazily (on read of that query by a real
plan, never by a preview) and swept when the daemon starts. `get_choice` returns the value with
the highest effective strength; the router order is unchanged (config alias > pick > stored
choice > normal resolution) and `Alternative.remembered` / `.strength` mark it. Old single-row
databases are migrated with strength 1.0.

**Reinforcement.**
- An explicit pick whose step succeeded reinforces the picked value; other stored values for the
  query are weakened ("pick over remembered default"), otherwise a strong old default would
  silently beat the new pick.
- A run whose clause resolved through a stored choice and succeeded becomes a *pending outcome*.
  It is reinforced the next time the engine is called (the next real run, a rating, or the
  learning RPC) unless a negative signal landed on it, or 30 s have passed, whichever the engine
  sees first. Nothing is scheduled.
- Rating a run Good reinforces every clause target that came from a choice or pick, and for a
  clause resolved normally with alternatives present it creates the choice at strength 1.0 (the
  user confirmed the default). The pending outcome of that run is cancelled so it is counted once.

**Weakening.** Rating a run Bad deletes the stored choice it came from (a pick is weakened);
negative implicit signals weaken it (below). Destructive intents (kill, close, restart, window
close), novel URLs and web searches are excluded from all learning.

**Signals** (table `signals(id, ts, log_id, kind, data_json)`):
- `pick {query, value, default_value}`: the user chose a non-default alternative.
- `rephrase {prev_log_id, prev_query, prev_value, new_query, new_value, gap_s}`: run B starts
  within `rephrase_window_s` (20) of run A finishing, A was not rated Good, A and B each have
  exactly one resolved target clause of the same kind family (app / url / file), the targets
  differ and B succeeds. Recorded against A; token overlap is not required. Effects: A's choice
  is weakened if it came from one; the pair (prev_query -> new_value) is counted, and when it has
  been seen `promote_after` (2) times, at any distance in time, a choice prev_query -> new_value
  is created at strength 1.0 and a `learned {query, value, from: "rephrase"}` signal is stored.
  A challenged run is never reinforced.
- `quick_close {value, alive_s}`: a tab Dex opened is closed within `quick_close_s` (8). The
  extension tracks tabs created by `tabs.open` (not reused ones) and sends
  `{type: "event", event: "tab.closed", data: {tabId, aliveMs}}` from `tabs.onRemoved`; the
  bridge hands it to `on_event`. Weakens the choice if the step came from one, else only recorded.
- `rated {rating}`: mirror of feedback, for one timeline. `repeat {query, value}`: the same
  normalized utterance resolved to the same target and succeeded again (recorded only).

`[learning] enabled = true`, `rephrase_window_s = 20`, `quick_close_s = 8`, `promote_after = 2`.
When disabled no signals are recorded and no automatic change is made; explicit picks still
persist and stored choices still apply. Previews and dry runs never write.

**Inspection and undo.** Every automatic change to `choices` (create, reinforce, weaken, delete,
promote, undo) is appended to `learn_log(id, ts, action, query, kind, value, before, after,
reason, signal_id)`. `dex learn status [--json]` shows choices with effective strength, picks,
age and how each was created, pending rephrase pairs (seen fewer than `promote_after` times) and
signal counts for 7 and 30 days; `dex learn log [--limit N] [--json]`; `dex learn undo <id>`
restores that entry's `before` strength (deleting the row when it was 0) and refuses when a
later entry touched the same row unless `--force`. RPC: `dex.learn {action status|log|undo, id?,
force?}`. The plan trace records, per clause, the stored choice used and its effective strength
(`choice: {value, strength}`); signals are linked to runs by `log_id` and appear in `dex feedback
export`. The pending outcome, last-run memory and repeat counters live in memory, so a daemon
restart forgets them (conservative: nothing is reinforced that was not seen to be unchallenged).

## Workflows
Record a task once in the browser, replay it with different values ("exam 115" -> "exam 117").
Recording is browser-only and shortcuts-only for now (never typed text), but sources are
pluggable: every source emits ONE event format and the compiler, storage, review and replay never
know which source produced an event.

**Events** (`workflows/events.py`). `RecEvent(ts, kind, surface, data)`, `Surface(kind page|window,
host, url, title, process, context, tab_id)`. Kinds: `open` (a tab/window appeared), `navigate`
{url, title, cause typed|link|redirect|reload|other}, `click` {name, role, href, nav}, `keys`
{combo}, `download` {filename, url}, `focus`. `RecordSource` (`name`, async `start(sink)`, async
`stop()`, `available() -> (bool, reason)`); `Recorder(sources)` starts the first available one and
fails with its reason ("browser extension not connected"). It keeps at most 300 events / 10
minutes; the limit is noticed on event arrival or the next palette summon (no timer) and the
recording goes to review. `UiaRecordSource` is a stub that documents the events a UI Automation
source will emit (window `focus`, `click` with a window surface, `keys`); the compiler already
handles them.

**Browser source.** The daemon calls `rec.start` / `rec.stop` on the extension; events come back as
`{type: "event", event: "rec.event", data: {kind, surface, data, ts}}` (bridge `subscribe`).
The extension (0.2.0, new `downloads` permission): `recorder.js` is pure logic over an injected
browser API (tabs.onCreated -> open, onActivated -> focus, webNavigation.onCommitted main frame ->
navigate with the cause from transitionType/qualifiers, emitted once the page completes or after
1.5 s so the title is final, downloads.onCreated -> download, container name as `surface.context`).
`rec_content.js` is injected into http(s) tabs while recording and uses the same selector,
`nameOf` and `roleOf` as `content.js`. It sends clicks on interactive elements (named like the
snapshot names them) and keyboard *shortcuts only*: combos with Ctrl/Alt/Meta plus a non-modifier
key, or bare Enter/Escape/Tab/F-keys. Printable characters, input values and anything at all from
a password field are never read. `click.nav` is set when a main-frame navigation or a new tab from
that tab follows within 1.5 s.

**Compiler** (`workflows/compile.py`, pure). `compile_events(name, events) -> WorkflowDraft(name,
template, slots, steps, warnings)`, `WfStep(kind, text, descriptor, expect_nav, flags)`. Dropped:
page `focus` events; `redirect`/`reload` navigations (a redirect updates the navigation that
started it with the final URL/title); navigations and new tabs within 1.5 s after a click (they
are its consequence: the click gets `expect_nav`); an `open` merges with the typed navigation that
follows; a `download` adds the flag "downloads <file>" to the click before it; duplicates. Steps:
`open_page` {url, title, host, context, mode}, `page_click` {name, role, href_host} (an empty name
is flagged "unnamed element - this step will not replay"), `keys` {combo}; on a window surface
`app_focus` {process, title}, `ui_click` {name, role}, `keys`. Consecutive identical steps collapse;
at most 40 steps. Anchoring: the compiler tracks the tab the steps so far act on (the anchor starts
as none and is set by any `open_page` or anchored step). Before a kept page `click` or `keys`
becomes a step on a different tab, it inserts an `open_page` synthesized from that event's surface
(url, title, host, context; normal templating), so a recording that begins by switching to an
already-open tab still starts with an open step (replay reuses the tab when its URL is open).
After a click with `expect_nav` the anchor stays on the tab; a click that opens a new tab (an
`open` right after it, or the first event on a new tab within 1.5 s of a `nav` click) moves the
anchor to the new tab without inserting anything. Window surfaces get the same effect from
`app_focus`, now also before the first window click/keys. Slots: the name loses leading open/run/do/start/the/my/a and "workflow"; every
number token that occurs as a whole token in a click name, page title or URL becomes a slot
(`n1`, ...); words stay constants unless toggled (`toggle_slot`, kind "word", `w1`); a number found
nowhere stays a constant with a warning. In steps the example is replaced by `{n1}` on whole
tokens; an `open_page` whose URL contains it gets a URL template, one where only the title
contains it becomes `mode: by_title` (the URL is opaque).

**Storage and matching.** `workflows(id, name, template, slots_json, steps_json, created, updated,
uses, last_used)` and `overrides(workflow_id, step_index, slot_key, value, ts)` (slot_key like
`n1=117`). Invoke with `[run|open|do|start|launch] [the] workflow <words>` or `<words> workflow`;
without the word "workflow" nothing changes. Matching is order-insensitive: every constant token of
a template must appear (fuzzily: ratio >= 85, or one edit for words of 4+ letters), the remaining
tokens fill the slots by kind (number slots take number tokens, including spoken numbers), leftover
tokens mean no match. Best = most constants matched, ties go to the most recently used; no match ->
"no workflow matching '<words>'" with the closest names. Recording commands: `learn|record|teach
[a] [new] workflow <name>`, `stop|finish|done recording`, `cancel recording`; they are whole-clause
commands and cannot be combined with others. While recording, any other command is refused with
"finish or cancel the recording first". CLI: `dex workflows list|show|delete --yes|export -o
FILE|import FILE`; RPC `dex.workflows`, `dex.resume`.

**Replay.** Planning expands the workflow into ordinary steps (so the preview shows them):
`open_page` -> `URL_OPEN` (url template filled; container from the recorded context);
`by_title` -> `UrlResolver.resolve(<filled title>, host_hint)` restricted to the recorded host with
the digit-lock; unresolved -> a step that fails with "couldn't find the '<title>' page on <host>"
(never a web search or a novel URL); `page_click` -> `PAGE_CLICK` carrying `expect_nav`,
`workflow_id`, `wf_step`, `slot_key` (a stored override replaces the query with its exact node
name); `keys` -> `UI_KEYS`; `app_focus` / `ui_click` -> `APP_FOCUS` / `UI_CLICK`. A workflow click
accepts only a ranked node that covers at least 80% of the recorded name's tokens (the general
ranker also accepts partial matches). With `expect_nav` the engine remembers the tab's URL, clicks,
then polls `tabs.get` until the URL changes or another tab takes over (warning "page did not
change after clicking '<name>'" on timeout, then it continues).

**Stop and ask.** When a workflow click finds nothing it trusts, the run stops with
`RunResult.needs_choice = Choice(workflow_id, wf_step, slot_key, prompt, options, resume_token)`:
the top five ranked names (digit-lock failures only when nothing else exists). The engine keeps the
rest of the run in memory (one pending run, 5 minute TTL). `engine.resume(token, index)` clicks
that node, stores the override (and a `learn_log` entry), and continues. The palette shows the
prompt and the options in the alternatives rows (Tab / Alt+n, Enter continues, Esc abandons).
`uses` / `last_used` change only on a fully successful run. Bad ratings on a workflow run never
touch `choices`.

**Recording UX.** `learn workflow <name>` starts the recorder, hides the palette and shows a small
always-on-top, non-activating badge: `recording "<name>" - N steps - <hotkey> to finish`. Summoning
the palette while recording (or hitting the limits) stops it, compiles and opens the palette in
review mode: context "Review workflow", the name in the entry (edits re-run slot detection after a
60 ms debounce), one row per step with `{n1}` placeholders and flagged steps coloured (row-level:
warning colour for a row with a placeholder, failure colour with the flag text for a flagged
one), a template + warnings line, and the hint `Enter save - Del remove step - Tab/Shift+Tab
select - Esc discard`. Up to 12 rows are shown, the rest summarized as "+N more". Enter saves (a
workflow with the same template needs a second Enter: "Replace existing workflow? Enter = yes");
Esc asks once ("Discard recording? Esc again = discard"). Nothing recorded -> "Nothing was
recorded". `cancel recording` discards without review. A daemon without a UI saves directly on
`dex run "stop recording"`.

## Daemon, CLI, UI
- `dex daemon [--no-ui] [--no-hotkeys] [--no-tray] [--config PATH]`: main thread = Tk (hidden
  palette) or, with `--no-ui`, just the asyncio loop. Engine + Bridge run on an asyncio loop in a
  worker thread. Hotkey listener thread posts to the UI thread. Single instance: when a daemon
  already answers on the port, the new one asks it to show the palette and exits 0.
- **Windowless start.** `dex start [--show]` spawns `pythonw.exe -m dex.main daemon --config
  <resolved path>` from the environment's own `Scripts` folder (detached, no console; with no
  pythonw it falls back to python.exe with `CREATE_NO_WINDOW`), waits up to 10 s for `dex.status`
  and prints one line. With `--show` it asks the new or existing daemon to focus the
  palette. Local client connections always use loopback directly. `dex stop` is an alias of `dex quit`; `dex restart` stops and starts. `python -m dex`
  works. Config is found by `--config` > `$DEX_CONFIG` > `./dex.toml` > the platform config dir;
  shortcuts and `dex start` always pass the resolved absolute path so the working directory does
  not matter.
- **Logging.** The daemon logs to `<data>/logs/daemon.log` (rotating, 1 MB x 3, INFO): start and
  stop, hotkey registration results, extension connect/disconnect, each run (utterance, ok, ms),
  voice errors, tray events and every unhandled exception (`sys.excepthook`,
  `threading.excepthook`, the asyncio loop handler). Under pythonw `sys.stdout` / `sys.stderr`
  are None; nothing writes to them without checking, so the file is the only output.
- **Install.** `dex install [--no-startup] [--no-start] [--dir FOLDER]` (Windows) creates
  `Start Menu\Programs\Dex.lnk` and `...\Programs\Startup\Dex.lnk` (the latter skipped with
  `--no-startup`) through `WScript.Shell`: target the environment's `pythonw.exe`, arguments
  `-m dex.main --config "<abs path>" start --show` for the menu and
  `-m dex.main daemon --config "<abs path>"` at login, working directory the config's folder, icon
  `dex.ico`. With no config anywhere it runs `dex init` first, and it ends with `dex start`.
  `--dir` writes `Dex.lnk` and `Startup\Dex.lnk` under FOLDER instead (tests). `dex uninstall`
  removes both. Other OSes print how to autostart manually. `dex doctor` also reports the log
  path, whether the startup shortcut exists and whether a tray is available.
- **Tray** (`ui/tray_win.py`, ctypes only; no tray elsewhere, one log line). `Shell_NotifyIconW`
  plus a hidden message-only window whose WndProc runs on the Tk thread (Tk's message pump
  dispatches it); the icon is re-added on the registered `TaskbarCreated` message and removed on
  exit. Tooltip `Dex` plus ` - extension offline`, ` - listening`, ` - recording`. Icon:
  `dex.ico` (idle, green), `dex-listening.ico` (red), `dex-recording.ico` (amber), all 16/32/48 px
  PNG-in-ICO package data generated by `scripts/make_icons.py` (stdlib only). Left click toggles
  the palette; right click shows the menu (`SetForegroundWindow` first so it closes properly):
  Open palette (hotkey), Start/Stop listening, Record a workflow... (palette prefilled with
  "learn workflow "), the extension status (disabled item), Open config file, Open log, Run
  doctor (in-process, written to `<data>/logs/doctor.txt` and opened), Start at login
  (checkable; toggles only the Startup shortcut), Quit Dex. The menu is data
  (`ui/tray_menu.build_menu(TrayStatus)`), so it is tested without Win32.
- `dex run "<utterance>" [--dry-run] [--yes] [--json]`: forwards to a running
  daemon (so the extension connection is used); otherwise runs in-process with a
  note that browser features are degraded.
- `dex repl`, `dex palette` (ask the daemon to show it), `dex doctor`, `dex sync`,
  `dex extension build`, `dex quit`, `dex choices ...`.
- `dex feedback list [--bad] [--good] [--since 7d] [--limit N] [--json]`,
  `dex feedback export [--bad] [--since ..] [-o FILE]` (Markdown: utterance, rating, note,
  time, version, plan steps, per-step results and warnings, trace as a JSON block),
  `dex feedback add good|bad [--note TEXT]` (rates the most recent run, through the daemon
  when it runs), `dex feedback clear --yes`. Client RPC: `dex.feedback {log_id?, rating, note}`.

### Trace
While planning, the router records one entry per clause on `plan.trace`: clause, parsed
intent/verb/target, the rule that fired (`alias`, `choice`, `app`, `site`, `file`, `folder`,
`system`, `literal`, `agent`, `process`, `page`, `search`), the best app name and score, the
top-5 URL candidates (url, title[:80], score, source, coverage) or top-5 file hits, typo
repairs, whether the embedder was used, the resulting step labels and any error. It reuses
what was already computed (no extra resolver calls) and is stored in `log.trace_json`.
- Palette: a pure state machine (`ui/palette_model.py`, no tkinter, unit-tested) plus a thin
  Tk view (`ui/palette.py`, lazy) that renders its `PaletteView`. It opens 680 px wide in
  the upper third of the screen and focuses the entry. Windows uses a borderless topmost
  window with rounded corners on Windows 11. X11 uses a managed dialog for activation. Rows,
  top to bottom, all but the entry collapsing to nothing when empty:
  1. context (9 pt, dim): left = the origin window as `Zen · <title>` (middle-truncated at 70
     characters, "no window" when there is none); right = a notice in the warning colour
     (e.g. "browser extension offline") or "listening…" in the failure colour while dictating;
  2. the entry (20 pt);
  3. preview: the planned steps joined with " › " using `describe`, tentative steps suffixed
     "?", plan errors in the failure colour, "· Enter twice to search the web" for a
     needs-confirm plan; with an empty entry the dimmed last run (with Good/Bad while it is
     unrated and under 10 minutes old) or the hint line;
  4. 0-5 alternative rows (kind tag app/site/file, label, dim detail, a dot on the default,
     the dim suffix "remembered" for a stored choice; the selected row has the entry
     background);
  5. status (results, warnings, failures, confirm prompt) and right-aligned flat `Good` / `Bad`.
  Keys: Enter runs (ignored while running; the confirm flow, Ctrl+G / Ctrl+B feedback and note
  mode are as before), Tab / Shift+Tab move the alternative selection (wrapping), Alt+1..5 pick
  one directly, Up / Down recall the last 50 distinct utterances from the log (Down past the
  newest restores what was being typed), Esc hides (skips the note in note mode, cancels
  dictation while listening: the daemon runs `hex dictation cancel`; the palette is not shown while listening). After a successful run
  the palette hides after 2.5 s (5 s for system results) unless a key was pressed or the
  pointer moved over it. Input steps leave it hidden (see Surfaces and input).
  The view requests previews through a single one-shot 60 ms `after` debounce (no repeating
  timers); results come back through `post()` carrying the request's sequence number and are
  dropped when stale. The palette only calls `on_run(RunRequest)`, `on_preview(text, seq)`,
  `on_feedback(log_id, rating, note)` and `on_cancel_listen()`. The daemon runs previews through
  a `PreviewScheduler` (one worker thread; while a preview is in flight only the newest pending
  request is kept), takes the history from `log`, and sets the notice from the bridge state.
- Hotkeys (`ui/hotkey.py`): Windows `RegisterHotKey` via ctypes (no dependency);
  other OSes via optional `pynput`. Defaults: palette `ctrl+alt+space`
  (`cmd+shift+space` on macOS), voice `ctrl+alt+d` (hold to talk, tap to lock; see Voice).

## Config
`dex.toml` lookup: `--config` > `$DEX_CONFIG` > `./dex.toml` > platform config dir.
Data dir: `$DEX_DATA_DIR` > `%LOCALAPPDATA%\dex` / `~/.local/share/dex` /
`~/Library/Application Support/dex`. Model dir: `$DEX_MODEL_DIR` > `<data>/models`.
Auth token: generated once at `<data>/token`.
Input: `[input] window_wait_s = 8`, `click_wait_s = 4`, `type_ready_s = 6`, `enabled = true`;
`[keys] "phrase" = "combo"` adds or overrides key aliases.
Files: `[folders.<name>] path, aliases`; `[files] roots = [desktop, documents, downloads]`,
`max_depth = 4`, `max_entries = 20000`, `skip = [.git, node_modules, __pycache__, .venv, AppData]`.

## Budgets (scripts/benchmark.py, fresh subprocess)
Peak RSS < 300 MB with the embedder loaded and 200 nodes encoded; plan latency
p50 < 50 ms over the golden commands; idle daemon target ~40 MB.

## Not built (yet)
Browser tab controls (back/reload/close tab), typing into pages, autostart at
login, alias-management CLI, options page for the extension, signed XPI,
real macOS/Linux verification.
