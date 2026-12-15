"""Hook switches: defaults from flags.json, then the local file, then the remote cache.

A reader for madness-sdk's settings spec (spec/README.md, "Settings spec"):

  flags.json                         registry: every switch, its type and default
  ~/.claude/hooks_config.json        local layer: installer, hand edits, `madctl flags set`
  ~/.claude/hooks_config.remote.json remote layer: the retained MQTT config, cached
                                     by session_start.py; `madctl flags set --device`

The highest layer that names a switch wins, except that the remote layer is
skipped for `remote: false` switches (the guards), and `null` means "not set".
Values are taken as written; `madctl flags` flags the ones that fail their type.
tests/test_flags.py runs the spec's conformance fixtures against `resolve`.

Stdlib only and Python 3.9 safe: guard_tool_use.py runs under plain python3 on
every Bash call. Every failure falls back to the caller's default.
"""

import json
import os
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent
REGISTRY = HOOKS_DIR / "flags.json"
CLAUDE_DIR = Path.home() / ".claude"
LOCAL = CLAUDE_DIR / "hooks_config.json"
REMOTE = CLAUDE_DIR / "hooks_config.remote.json"

_registry_cache = None


def _read(path):
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def registry():
    """The registry's `settings` object ({} if flags.json is missing or broken)."""
    global _registry_cache
    if _registry_cache is None:
        settings = _read(REGISTRY).get("settings")
        _registry_cache = settings if isinstance(settings, dict) else {}
    return _registry_cache


def layers():
    """(name, kind, values), lowest first."""
    return [("local", "local", _read(LOCAL)), ("remote", "remote", _read(REMOTE))]


def resolve(settings, layer_list, key, caller_default=None):
    """(value, source) for `key`, per the spec."""
    setting = settings.get(key)
    if isinstance(setting, dict) and "default" in setting:
        value, remote_ok = setting["default"], setting.get("remote", True) is not False
    else:
        value, remote_ok = caller_default, True
    source = "default"
    for name, kind, values in layer_list:
        found = values.get(key)
        if found is None or (kind == "remote" and not remote_ok):
            continue
        value, source = found, name
    return value, source


def cfg(key, default=True):
    """A hook's switch. `default` applies only to a key flags.json doesn't list."""
    try:
        return resolve(registry(), layers(), key, default)[0]
    except Exception:
        return default


def write_remote_cache(values):
    """Replace the remote layer cache (atomic). Returns False on any failure."""
    try:
        CLAUDE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = REMOTE.with_name(".%s.tmp-%d" % (REMOTE.name, os.getpid()))
        tmp.write_text(json.dumps(values, indent=2) + "\n")
        tmp.replace(REMOTE)
        return True
    except OSError:
        return False
