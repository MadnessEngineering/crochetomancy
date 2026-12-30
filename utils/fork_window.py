"""Open background forks in their own Warp window, already attached.

`/fork` (and any other fork) spawns a background session; reaching it
normally means a new pane → `claude agents` → hunt the list. On
SessionStart with source "fork" we instead write a Warp launch
configuration that runs `claude attach <id8>` and open it via
`warp://launch/<file>`.

Warp quirks (verified against Warp v0.2025.10.29):
  - The URI path must be a file name relative to
    `~/.warp/launch_configurations/`. Absolute paths are rejected
    ("couldn't turn launch link into path") and subfolders don't launch,
    so configs live top-level as `claude-fork-<id8>.yaml` and get pruned.
  - The config's `name:` must equal the file stem, or Warp logs
    "couldn't find a matching file path" (v0.2026.10.07; every fork
    before this fix failed that way).
  - A freshly written config only resolves once Warp's watcher indexes
    it, so the open runs from a detached `sleep 3`.
  - The window opens without stealing focus from a quake-mode terminal.

Skips silently unless: macOS, Warp installed, source == "fork", and the
session is a background job (has `<config dir>/jobs/<id8>/`) — a foreground
fork is already in front of you.

Moving a session to the background (not forking it) also arrives as
SessionStart source "fork" with a job dir, so it opens a tab too. The job's
state.json tells them apart: a real fork carries `forkParentSessionId`, a
backgrounded session doesn't. Each kind has its own switch in hooks_config:
`fork_window_on_fork` and `fork_window_on_background` (both default on). A
backgrounded tab is titled `⇣ <project> <id8>` instead of `⑂`. The config dir follows CLAUDE_CONFIG_DIR, so
a fork from a profile alias (`emclau`) attaches back into that profile.

Shellomancy (our Warp fork) first: when a Shellomancy app with local control is
running, the fork opens as a new TAB there via its local-control API
(`shellomancy_client.open_tab`), no launch config or watcher delay. If it isn't
running or anything fails, the Warp window path above runs instead. Disable with
`"fork_shellomancy": false` in hooks_config.

An untargeted `tab.create` lands in the key window, and with no key window and more
than one window (quake + main) the app refuses it. That is the usual state by the time
this hook runs: SessionStart spends seconds before reaching here, long enough to have
dismissed the quake window, and a /fork sent from the phone finds the app in the
background. So on that refusal the tab goes to the quake window (else the first one)
without raising the app. Failures are appended to `<config dir>/fork_window.log`.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from utils.session_color import CLAUDE_DIR, color_for_project, detect_project

LAUNCH_DIR = Path.home() / ".warp" / "launch_configurations"
CONFIG_PREFIX = "claude-fork-"
PRUNE_AFTER_SECONDS = 24 * 3600
OPEN_DELAY_SECONDS = 3
WARP_APP_GLOBS = ("/Applications/Warp*.app", str(Path.home() / "Applications" / "Warp*.app"))
SHELLOMANCY_CLIENT_DIR = (
    Path(os.environ.get("SEAT_OF_MADNESS", Path.home() / "lab" / "madness_interactive"))
    / "projects" / "common" / "shellomancy" / "script" / "shellomancy_client"
)
# Session ids are UUIDs; the id8 goes into a shell command, so accept hex only.
SHORT_ID_RE = re.compile(r"[0-9a-f]{8}")
NO_KEY_WINDOW_CODES = {"ambiguous_target", "missing_target"}
LOG_NAME = "fork_window.log"

# Warp tab colors are ANSI-named; map Claude Code's /color palette onto them.
WARP_TAB_COLORS = {
    "red": "red", "blue": "blue", "green": "green", "yellow": "yellow",
    "purple": "magenta", "pink": "magenta", "orange": "yellow", "cyan": "cyan",
}


def warp_installed():
    for pattern in WARP_APP_GLOBS:
        root, _, glob = pattern.rpartition("/")
        if any(Path(root).glob(glob)):
            return True
    return False


def _prune_old_configs():
    cutoff = time.time() - PRUNE_AFTER_SECONDS
    for path in LAUNCH_DIR.glob(f"{CONFIG_PREFIX}*.yaml"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except Exception:
            pass


def job_kind(short_id):
    """"fork" or "background", from the job's state.json. Unreadable or
    missing state counts as a fork, the case this hook was built for."""
    try:
        state = json.loads((CLAUDE_DIR / "jobs" / short_id / "state.json").read_text())
    except Exception:
        return "fork"
    return "fork" if state.get("forkParentSessionId") else "background"


def _tab_title(project, short_id, kind):
    glyph = "⇣" if kind == "background" else "⑂"
    return f"{glyph} {project} {short_id}"


def _attach_command(short_id):
    claude = shutil.which("claude") or "claude"
    attach = f"{shlex.quote(claude)} attach {short_id}"
    # Non-default profile (e.g. `emclau`): attach through the same config dir,
    # or the fork is invisible to the default daemon.
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    if config_dir:
        attach = f"CLAUDE_CONFIG_DIR={shlex.quote(config_dir)} {attach}"
    return attach


def _shellomancy_client():
    """Import the Shellomancy client from the lab checkout, or None."""
    if not (SHELLOMANCY_CLIENT_DIR / "shellomancy_client.py").is_file():
        return None
    if str(SHELLOMANCY_CLIENT_DIR) not in sys.path:
        sys.path.insert(0, str(SHELLOMANCY_CLIENT_DIR))
    try:
        import shellomancy_client
    except Exception:
        return None
    return shellomancy_client


def _log(short_id, message):
    try:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        with open(CLAUDE_DIR / LOG_NAME, "a") as log:
            log.write(f"{stamp} {short_id} {message}\n")
    except Exception:
        pass


def _parking_window_id(client, instance):
    """The quake window's id, else the first window's, else None."""
    windows = client.send("window.list", instance=instance).get("windows") or []
    quake = [window for window in windows if window.get("is_quake")]
    for window in quake + windows:
        if window.get("window_id") is not None:
            return str(window["window_id"])
    return None


def open_fork_in_shellomancy(short_id, cwd, project, color, kind="fork"):
    """Open the fork as a Shellomancy tab. True only if the app accepted it."""
    client = _shellomancy_client()
    if client is None:
        return False
    try:
        instances = client.list_instances()
        if not instances:
            return False
        tab = dict(
            command=_attach_command(short_id),
            cwd=str(cwd),
            title=_tab_title(project, short_id, kind),
            color=WARP_TAB_COLORS.get(color, "blue"),
            instance=instances[0],
        )
        try:
            client.open_tab(**tab)
        except client.ShellomancyError as err:
            if err.code not in NO_KEY_WINDOW_CODES:
                raise
            window_id = _parking_window_id(client, instances[0])
            if window_id is None:
                raise
            client.open_tab(**tab, window_id=window_id, focus=False)
        return True
    except Exception as err:
        _log(short_id, f"shellomancy tab failed, falling back to Warp: {err}")
        return False


def _write_launch_config(short_id, cwd, project, color, kind="fork"):
    # JSON strings are valid YAML scalars — sidesteps quoting paths/titles by hand.
    def q(s): return json.dumps(s, ensure_ascii=False)
    attach = _attach_command(short_id)
    stem = f"{CONFIG_PREFIX}{short_id}"
    lines = [
        "---",
        # Warp resolves warp://launch/<file> by config name — must equal the file stem.
        f"name: {stem}",
        "windows:",
        "  - tabs:",
        f"      - title: {q(_tab_title(project, short_id, kind))}",
        f"        color: {WARP_TAB_COLORS.get(color, 'blue')}",
        "        layout:",
        f"          cwd: {q(str(cwd))}",
        "          commands:",
        f"            - exec: {q(attach)}",
    ]
    path = LAUNCH_DIR / f"{stem}.yaml"
    path.write_text("\n".join(lines) + "\n")
    return path


def open_fork_window(input_data, use_shellomancy=True, on_fork=True, on_background=True):
    """Returns "shellomancy" when a Shellomancy tab opened, the launch config
    path when a Warp window was requested, else None. `on_fork` /
    `on_background` switch each kind of job off on its own."""
    try:
        if sys.platform != "darwin" or input_data.get("source") != "fork":
            return None
        session_id = input_data.get("session_id") or ""
        short_id = session_id[:8]
        if not SHORT_ID_RE.fullmatch(short_id) or not (CLAUDE_DIR / "jobs" / short_id).is_dir():
            return None
        kind = job_kind(short_id)
        if not (on_fork if kind == "fork" else on_background):
            return None
        cwd = input_data.get("cwd") or str(Path.cwd())
        project = detect_project(cwd)
        color = color_for_project(project)
        if use_shellomancy and open_fork_in_shellomancy(short_id, cwd, project, color, kind):
            return "shellomancy"
        if not warp_installed():
            return None
        LAUNCH_DIR.mkdir(parents=True, exist_ok=True)
        _prune_old_configs()
        path = _write_launch_config(short_id, cwd, project, color, kind)
        # Detached delay: a brand-new config isn't resolvable until Warp's
        # file watcher indexes it (immediate opens silently no-op ~half the time).
        subprocess.Popen(
            ["sh", "-c", f"sleep {OPEN_DELAY_SECONDS}; open 'warp://launch/{path.name}'"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        return path
    except Exception:
        return None
