"""Hook switches resolve per madness-sdk's settings spec, and nothing writes
remote values into the local file any more.

Run: uv run --python 3.12 --with pymongo --with python-dotenv python tests/test_flags.py
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOOKS))

import utils.flags as flags  # noqa: E402

# Lab layout: hooks → claude-prime → Anathesmelt → lab root.
SDK_FIXTURES = Path(os.environ.get(
    "MADNESS_SDK_FIXTURES",
    HOOKS.parents[2] / "projects" / "common" / "madness-sdk" / "spec" / "settings-fixtures.json",
))

# ── conformance: the spec's resolve cases ──────────────────────────────────
if SDK_FIXTURES.exists():
    fx = json.loads(SDK_FIXTURES.read_text())
    settings = fx["registry"]["settings"]
    for case in fx["resolve"]:
        layers = [("local", "local", case["local"]), ("remote", "remote", case["remote"])]
        value, source = flags.resolve(settings, layers, case["key"], case.get("callerDefault"))
        want = case["expect"]
        assert (value, source) == (want["value"], want["source"]), (case["name"], value, source)
    print(f"ok  {len(fx['resolve'])} madness-sdk resolve fixtures pass")
else:
    print(f"skip  conformance: no fixtures at {SDK_FIXTURES} (set MADNESS_SDK_FIXTURES)")

# ── the registry covers every switch the hooks read ─────────────────────────
registry = json.loads((HOOKS / "flags.json").read_text())["settings"]
read_keys = set()
for path in [*HOOKS.glob("*.py"), *HOOKS.glob("utils/*.py")]:
    read_keys |= set(re.findall(r"_cfg\(\s*['\"]([a-z_]+)['\"]", path.read_text()))
missing = read_keys - set(registry)
assert not missing, f"read by hooks but not in flags.json: {sorted(missing)}"
unread = set(registry) - read_keys
assert not unread, f"in flags.json but no hook reads it: {sorted(unread)}"
kinds = {"bool": bool, "enum": str, "string": str, "integer": int}
for key, s in registry.items():
    assert isinstance(s["default"], kinds[s["type"]]), key
    if s["type"] == "enum":
        assert s["default"] in s["choices"], key
assert {k for k, s in registry.items() if s.get("remote") is False} == {
    "guard_git_add_all", "guard_piped_verification", "guard_gcloud_preflight"}
# Same effective defaults as the old call sites: on, except these two, plus
# the neighbors block's tunables (utils/neighbors.py holds the same defaults).
off_or_other = {k: s["default"] for k, s in registry.items() if s["default"] is not True}
assert off_or_other == {"git_context_injection": False, "session_title": "once",
                        "neighbors_window_minutes": 30, "neighbors_max": 3,
                        "neighbors_prompt_chars": 100}, off_or_other
import utils.neighbors as nb  # noqa: E402
assert (nb.WINDOW_MINUTES, nb.MAX_NEIGHBORS, nb.PROMPT_HEAD) == (30, 3, 100), "defaults drifted"
print(f"ok  flags.json lists exactly the {len(read_keys)} switches the hooks read; guards are local-only")

# ── cfg() through real files ────────────────────────────────────────────────
tmp = Path(tempfile.mkdtemp())
flags.LOCAL, flags.REMOTE = tmp / "hooks_config.json", tmp / "hooks_config.remote.json"
flags.CLAUDE_DIR = tmp

assert flags.cfg("autocommit") is True and flags.cfg("git_context_injection") is False
assert flags.cfg("not_a_switch", "fallback") == "fallback"
flags.LOCAL.write_text(json.dumps({"autocommit": False, "session_title": "off"}))
flags.REMOTE.write_text(json.dumps({"session_title": "always", "guard_git_add_all": False, "tts_notify": None}))
assert flags.cfg("autocommit") is False, "local beats default"
assert flags.cfg("session_title") == "always", "remote beats local"
assert flags.cfg("guard_git_add_all") is True, "remote can't touch a guard"
assert flags.cfg("tts_notify") is True, "null means not set"
flags.REMOTE.write_text("not json")
assert flags.cfg("session_title") == "off", "a broken remote cache is an empty layer"
print("ok  cfg(): default < local < remote, guards pinned local, null and junk ignored")

# ── refresh_hooks_config only ever writes the remote cache ─────────────────
spec = importlib.util.spec_from_file_location("ss", HOOKS / "session_start.py")
ss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ss)
flags.REMOTE.write_text(json.dumps({"stop_mqtt": False}))
local_before = flags.LOCAL.read_text()


def refresh_with(reachable, raw):
    ss._mqtt_get_retained = lambda topic, timeout=0.5: (reachable, raw)
    ss.refresh_hooks_config()
    return json.loads(flags.REMOTE.read_text())


assert refresh_with(False, None) == {"stop_mqtt": False}, "unreachable broker keeps the cache"
assert refresh_with(True, '{"task_mqtt": false}') == {"task_mqtt": False}
assert refresh_with(True, "[1, 2]") == {"task_mqtt": False}, "non-object payload ignored"
assert refresh_with(True, None) == {}, "nothing retained empties the cache"
assert flags.LOCAL.read_text() == local_before, "local file was rewritten"
print("ok  refresh writes only hooks_config.remote.json; local file untouched")

# ── the live guard: remote can't switch it off, local can ──────────────────
home = Path(tempfile.mkdtemp())
(home / ".claude").mkdir()
payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git add " + "-A"}})


def guard_exit():
    return subprocess.run([sys.executable, str(HOOKS / "guard_tool_use.py")], input=payload,
                          text=True, capture_output=True, env={**os.environ, "HOME": str(home)}).returncode


(home / ".claude" / "hooks_config.remote.json").write_text(json.dumps({"guard_git_add_all": False}))
assert guard_exit() == 2, "remote layer switched a guard off"
(home / ".claude" / "hooks_config.json").write_text(json.dumps({"guard_git_add_all": False}))
assert guard_exit() == 0, "local switch-off didn't take"
print("ok  guard blocks despite a remote 'off'; a local 'off' still works")
