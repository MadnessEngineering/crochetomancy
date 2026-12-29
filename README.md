# Crochetomancy

Claude Code hooks, woven into a loadout you can pick apart.

Every hook event Claude Code fires — session start/end, each prompt, each tool
call, subagents, compaction, tasks, permission prompts — gets caught here and
turned into something useful: MongoDB event logs, MQTT broadcasts your other
agents and dashboards can subscribe to, todo context injected back into your
prompts, autocommits when a session stops.

Nothing is mandatory. You install *integration groups*, and every group degrades
to a no-op when its dependency is absent. `python3` alone gets you a working
install; Mongo, MQTT, node and `titancall` each light up more of it.

## Quick start

```bash
git clone https://github.com/MadnessEngineering/crochetomancy.git ~/.claude/hooks
python3 ~/.claude/hooks/install.py
```

That opens a picker. Or name the groups yourself:

```bash
python3 ~/.claude/hooks/install.py install --groups mqtt,omnispindle --yes
python3 ~/.claude/hooks/install.py status
python3 ~/.claude/hooks/install.py uninstall
```

Start a new Claude Code session afterwards — hooks are read from
`settings.json` at session start.

The installer is stdlib-only python3 and does no network access: the clone is
already in place, so it only wires it up.

### Optional python packages

```bash
pip install pymongo      # Mongo logging + Omnispindle todo sync
```

The import is wrapped — without it the affected hooks return quietly instead
of failing, and Claude Code never sees an error. MQTT needs no package:
`utils/mqtt_publish.py` is a small stdlib MQTT 3.1.1 client. Point it at your
broker with `MADNESS_MQTT_HOST` / `MADNESS_MQTT_PORT` (default
`localhost:1883`).

## Groups

| Group | Needs | What you get |
|---|---|---|
| `core` *(always installed)* | python3 | Session bootstrap + todo context, prompt capture, agent auto-naming, stop-hook autocommit |
| `mongo` | `pymongo` + a mongod | Every event logged into per-project `claudehooks_*` databases; each prompt told which other sessions share its repos |
| `mqtt` | a broker at `MADNESS_MQTT_HOST:MADNESS_MQTT_PORT` | The whole lifecycle published to `status/{DeNa}/claude/#` |
| `omnispindle` | `pymongo` + a mongod | Active todos injected into prompts; Claude tasks mirrored into the `swarmonomicon` todos collection |
| `tinker` | node | Tinker-mode persona: activation banner, per-prompt mode tracking |
| `titancall` | a `titancall` binary | Fire-and-forget push notifications on every lifecycle beat |

`mongo` and `mqtt` both pull in the same hidden telemetry fragment — the 14
event hooks that produce the data. Selecting both wires them once.

Groups are additive: `install --groups mqtt` on top of an existing install adds
MQTT without disturbing what's already there. To *remove* a group, run
`uninstall` and reinstall the set you want — a precise shrink isn't safe while
the sidecar's command list is shared with the madhub installer (below).

## What it touches

| File | How |
|---|---|
| `~/.claude/settings.json` | Appends hook entries, deduped by exact command string. Your own entries are never rewritten, reordered, or removed. |
| `~/.claude/hooks_config.json` | Writes the feature flags the selected groups own; unknown keys are preserved. |
| `~/.claude/.madness-loadout.json` | Sidecar recording exactly which commands we added, so `uninstall` removes precisely those. |

Writes are atomic (`os.replace`). `install.py --home /tmp/scratch …` points the
whole thing at a throwaway directory, which is how the install paths are tested.

## Hooks

| Hook | Event | Does |
|---|---|---|
| `session_start.py` | SessionStart | Refreshes the flag config, optional `git pull` of main, builds todo + git context, sets the session title (per `session_title`), publishes retained session/git context |
| `user_prompt_submit.py` | UserPromptSubmit | Stores each prompt, names the agent via local Ollama (Anthropic fallback), injects active Omnispindle todos and the other sessions live in the same repos |
| `pre_tool_use.py` | PreToolUse | Activity heartbeat + tool-call logging + session presence |
| `post_tool_use.py` | PostToolUse | Result logging, heartbeat, agent/tool correlation ids |
| `post_tool_use_failure.py` | PostToolUseFailure | Failure logging + notification publish |
| `notification.py` | Notification | Notification logging + MQTT publish (`--notify`) |
| `subagent_start.py` | SubagentStart | Opens a subagent span (agent id/type) |
| `subagent_stop.py` | SubagentStop | Closes the span, archives the subagent transcript, optional TTS announce (`--notify`) |
| `pre_compact.py` | PreCompact | Snapshots context before compaction |
| `post_compact.py` | PostCompact | Signals compaction done, attaches usage stats |
| `session_end.py` | SessionEnd | Final usage summary, clears retained context, pushes commits |
| `task_events.py` | TaskCreated / TaskCompleted | Task lifecycle to Mongo + MQTT, mirrors tasks into Omnispindle todos (`--event created\|completed`) |
| `permission_events.py` | PermissionRequest / PermissionDenied | Records permission decisions (`--event request\|denied`) |
| `teammate_idle.py` | TeammateIdle | Publishes idle agents so siblings can pick up work |
| `stop.py` | Stop | Transcript archive, autocommit with a generated message (`--autocommit`), optional TTS |
| `tinker-activate.js` | SessionStart | Injects the tinker-mode persona |
| `tinker-mode-tracker.js` | UserPromptSubmit | Tracks mode changes per prompt |

Helpers live in `utils/`: `usage_stats.py`, `llm/` (ollama, anthropic, openai
naming + commit messages), `tts/` (elevenlabs, openai, pyttsx3 — first one whose
API key is present wins).

See `MONGODB_README.md` for the collection layout and
`query_mongodb_example.py` for reading your own logs back.

### Other sessions in the same repo

Parallel sessions in one working tree can't see each other. With
`session_neighbors` on (the default) and `mongo_logging` on, every prompt
can carry a short block like this:

```
[Other Claude sessions live in Inventorium in the last 30 min]
• 4c0f8355 · 3m ago · in Inventorium · asked “fix the chip size on queue cards” · edited src/theme.js
They share this working tree: check git status / git log before redoing their work.
```

It lists up to 3 sessions seen in the last 30 minutes that share a repo with
this one, by their folder or by the files they edited, so a session started
at the lab root counts in the submodules it edits. A session is listed when
first seen and again when its prompt or edits change. It only knows about
Edit/Write calls on this machine: edits made through Bash (`sed -i`,
`printf >`) aren't seen. The data is `claude_presence.sessions`, described in
`MONGODB_README.md`.

Tune it with `madctl flags`, like any switch (`--device <DeNa>` sets it on
another machine):

| Switch | Default | Range | Sets |
|---|---|---|---|
| `session_neighbors` | on | | the whole feature (needs `mongo_logging` on too) |
| `neighbors_window_minutes` | 30 | 1–1440 | how long after its last call a session still counts as live |
| `neighbors_max` | 3 | 1–10 | sessions listed per block |
| `neighbors_prompt_chars` | 100 | 0–300 | prompt characters stored and shared; `0` stores none |

```sh
madctl flags set neighbors_prompt_chars 0     # share edits, never prompt text
madctl flags unset neighbors_prompt_chars     # back to the default
```

To see what each live session will be told on its next prompt, without
changing anything:

```sh
uv run --script ~/.claude/hooks/show_neighbors.py          # every live session
uv run --script ~/.claude/hooks/show_neighbors.py --full   # whole blocks, as on a first prompt
uv run --script ~/.claude/hooks/show_neighbors.py f2f6     # one session, by id prefix
```

## Environment

| Variable | Default | Used for |
|---|---|---|
| `CLAUDE_MONGO_URI` | `mongodb://localhost:27017/` | Hook event logging |
| `MONGODB_URI` | `mongodb://localhost:27017/` | Omnispindle todo sync |
| `MONGODB_DB` | `swarmonomicon` | Omnispindle todo database |
| `MADNESS_MQTT_HOST` | `localhost` | `mosquitto_pub` retained topics |
| `DeNa` | `macbook` | Device name — the `status/{DeNa}/claude/…` topic prefix |
| `ELEVENLABS_API_KEY` / `OPENAI_API_KEY` | — | TTS engine selection |
| `ANTHROPIC_API_KEY` | — | Agent naming / commit messages when Ollama is unavailable |

With `python-dotenv` installed, the hooks also read the variables above from a
`.env`: the first one found walking up from the hooks folder (for an install in
`~/.claude/hooks`, that reaches `~/.env`). Only the variables the hooks use are
taken from it (`utils/hook_env.py` lists them), and a variable that's already
set wins. Nothing else in that file reaches the hook processes. The project
you're working in doesn't matter: its own `.env` is not read.

## Feature flags

Every switch the hooks read is defined once, in [`flags.json`](flags.json): its
type, default, group and meaning. It follows madness-sdk's settings spec, and
`utils/flags.py` is the reader every hook's `_cfg` calls. Change switches with
`madctl flags` (madness-sdk), or by hand:

| Layer | File | Written by |
|---|---|---|
| default | `flags.json` | this repo |
| local | `~/.claude/hooks_config.json` | the installer, hand edits, `madctl flags set` |
| remote | `~/.claude/hooks_config.remote.json` | `session_start.py`, caching the retained MQTT message |

The highest layer that names a switch wins, and `null` means "not set". The
guards (`guard_*`) are `remote: false`: a remote value for them is ignored, so
nobody on the broker can switch a guard off. Values are taken as written, so a
hand-typed `"off"` for a bool reads as truthy; `madctl flags` marks such values
invalid. `install.py` still writes the flags its groups own into the local file,
and `install.py status` lists every switch in `flags.json` with the value the
hooks get, its source, and the group that installs it (`—` for none).

`madctl flags` lists all of them with value and source. Groups: `core`,
`guard`, `omnispindle`, `mongo`, `mqtt`, `telemetry`, `session`,
`experimental`. Two are not plain on/off switches:

- `git_context_injection` defaults to off.
- `session_title` is `once` (default), `off` or `always`. It decides when the
  hooks set the visible session title (full UUID, `· slug` once named):

| Value | Behavior |
|---|---|
| `"once"` (default) | Only while the session has no title; never replaces a rename, an app-set title or Claude's ai-title |
| `"off"` / `false` | Never set a title — Claude's own ai-title shows |
| `"always"` / `true` | Every SessionStart, the old behavior — clobbers renames on resume |

MQTT and Mongo get the UUID `session_title` regardless.

### Remote control

`status/{DeNa}/claude/hooks_config` holds a retained JSON object of switches for
one machine. `madctl flags set <key> <value> --device <DeNa>` edits it;
`madctl flags unset <key> --device <DeNa>` removes a key. At session start,
`session_start.py` caches the retained message as the remote layer. It never
merges it into `hooks_config.json`, so clearing the message clears its effect,
and `madctl` can say which layer a value came from. An unreachable broker keeps
the last cache; a reachable one with nothing retained empties it.

A remote value beats the local one (except for guards); `madctl flags` warns
when that happens.

## Graceful degradation

Every integration is optional at runtime, not just install time:

- No `pymongo` → Mongo writes skipped, no cost. mongod *unreachable* is the
  expensive case: pymongo burns its full `serverSelectionTimeoutMS` (500 ms)
  before giving up, and on `pre_tool_use`/`post_tool_use` that is 500 ms **per
  tool call**. Reachable mongod costs ~0 — see [Cost per tool call](#cost-per-tool-call).
  Session presence (`session_neighbors`) adds its own write of ~4 ms when
  mongod answers; when it can't connect, it skips presence for 60 s
  (`~/.cache/claude-hooks/presence_down-*` marker) instead of paying again.
- Broker unreachable → the first publish times out (0.5 s), then every hook
  skips MQTT for 60 s (`~/.claude/.mqtt_down` marker), so an offline laptop
  pays one timeout a minute, not one per tool call.
- No `titancall` / `node` → those commands fail in the background; hook exit codes are unaffected.
- No TTS engine or API key → announcements skipped silently.

Hooks exit 0 on any internal error by design. A broken integration must never
block your prompt.

## Cost per tool call

`pre_tool_use.py` and `post_tool_use.py` are the only hooks that fire on *every*
tool call, and they block the agent loop while they run. Everything else fires
per session, per prompt, or per subagent, where a few hundred ms is noise.

Measured on macOS / python 3.13, `pre_tool_use.py` end to end:

| Condition | Wall |
|---|---|
| mongod reachable (normal) | 0.34 s |
| mongod refused, or host blackholed | 0.86 s |
| `mongo_logging=false` | 0.34 s |
| `mongo_logging` + `activity_heartbeat` both off | 0.34 s |

Two things fall out of that table. The Mongo write itself is ~free when mongod
answers — turning `mongo_logging` off buys nothing. And the 0.34 s floor is
mostly `import pymongo` (~175 ms) plus, at the time of measurement,
`import dvttestkit` (~145 ms); both were imported at module scope, so you paid
them whether or not the flags were on. Actual work is ~15 ms. MQTT now uses
the stdlib publisher in `utils/mqtt_publish.py` instead of dvttestkit; these
numbers haven't been re-measured since.

### The fast-exit contract

Both hooks end in `_fast_exit()` — flush stdio, then `os._exit(0)` — instead of
`sys.exit(0)`. **This is deliberate. Do not "clean it up" back to `sys.exit`.**

`sys.exit` runs full interpreter teardown, and pymongo's shutdown alone costs
~575 ms. That is invisible from inside the script: in-script timestamps show the
hook finishing in ~15 ms of work, while the process takes ~950 ms. Skipping
teardown took the hook from 0.95 s to 0.34 s — roughly 31 minutes of blocked
wall clock reclaimed over a 6-day, ~1800-tool-call window.

Nothing is lost by exiting early:

- `insert_one` / `update_one` are acknowledged by the server before we return.
- `utils.mqtt_publish.publish()` sends the QoS-0 PUBLISH and DISCONNECT on its
  own socket before returning, so the heartbeat is already out.
- `os._exit` skips atexit handlers **and stdio flush** — hence the explicit
  flush. Drop it and any `print()` in the hook silently disappears.

To re-measure after changing these hooks: compare `/usr/bin/time -p python3
pre_tool_use.py` against a timestamp printed from an `atexit` handler. The gap
between them is teardown, and it is the number that matters.

## Alternative: install via madhub

[madnessDesktop](https://github.com/MadnessEngineering/madnessDesktop) installs
the same hooks along a different axis — *tiers* (`minimal`, `standard`, `full`)
picked from a preferences panel, which also clones and updates the repo for you.

Both installers read `loadout-manifest.json`, and every group command string is
byte-identical to its tier counterpart. That's deliberate:

- Install a tier in madhub, then `install.py install --groups mqtt` → zero
  duplicate wiring; only what's genuinely missing is added.
- `uninstall` from either one removes exactly what the sidecar records.
- The sidecar is a superset shape: `install.py` preserves madhub's `tier` field,
  madhub keeps the `installedCommands` list it needs.

Two things to know:

- Flags are written deterministically, so a managed flag no selected group owns
  is written `false`. Running `install.py` over a madhub `standard` install
  therefore quiets `mongo_logging` unless you include the `mongo` group.
- Dedupe is by *exact* command string. A hand-rolled entry that runs the same
  hook with different arguments (say `user_prompt_submit.py --log-only …`) or
  through a different path isn't recognised as the same wiring, so installing
  would add a second copy and the hook would fire twice.

The installer warns about both before writing anything.

## Layout

```
install.py               group installer (stdlib only)
loadout-manifest.json    groups + tiers catalog, single source of wiring truth
*.py                     the hooks themselves
utils/                   usage stats, LLM helpers, TTS engines
tinker-*.js              tinker-mode persona scripts
MONGODB_README.md        collection reference
```

Part of the [Madness Interactive](https://madnessinteractive.cc) workshop.

MIT licensed — see [LICENSE](LICENSE).
