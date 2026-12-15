"""install.py status lists every switch in flags.json, with the value the hooks
get and the layer it came from, not just the flags an installer group owns.

Run: python3 tests/test_install_status.py
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent
registry = json.loads((HOOKS / "flags.json").read_text())["settings"]
manifest = json.loads((HOOKS / "loadout-manifest.json").read_text())

owned = {f for g in manifest["groups"].values() for f in g.get("flags") or []}
assert owned <= set(registry), f"groups own flags flags.json lacks: {sorted(owned - set(registry))}"
print(f"ok  all {len(owned)} installer-managed flags are in flags.json ({len(registry)} total)")


def status(home, hooks_dir=HOOKS):
    out = subprocess.run(
        [sys.executable, str(HOOKS / "install.py"), "--home", str(home),
         "--hooks-dir", str(hooks_dir), "status"],
        capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return out.stdout


def row(text, key):
    match = re.search(r"^   . %s +(.+)$" % re.escape(key), text, re.M)
    assert match, f"{key} not listed"
    return match.group(1).split()


home = Path(tempfile.mkdtemp())
claude = home / ".claude"
claude.mkdir()
(claude / "hooks_config.json").write_text(json.dumps(
    {"autocommit": False, "tts_notify": "off", "typo_flag": 1, "session_title": "once"}))
(claude / "hooks_config.remote.json").write_text(json.dumps(
    {"session_title": "always", "guard_piped_verification": False, "old_remote": True}))
out = status(home)

for key in registry:
    row(out, key)
print(f"ok  every one of the {len(registry)} switches is listed")

assert row(out, "autocommit") == ["off", "local", "core"]
assert row(out, "session_title") == ["always", "remote", "—"]
assert row(out, "guard_piped_verification") == ["on", "default", "guard"], "remote moved a guard"
assert row(out, "git_context_injection") == ["off", "default", "—"]
assert row(out, "tts_notify")[:2] == ['"off"', "(invalid)"]
assert "typo_flag" in out and "old_remote" in out and "not in flags.json" in out
print("ok  values, sources and owners right; guard ignores remote; invalid and stray keys reported")

# An old clone without flags.json still reports the installer's flags.
old = Path(tempfile.mkdtemp())
shutil.copy(HOOKS / "loadout-manifest.json", old / "loadout-manifest.json")
out = status(home, hooks_dir=old)
assert "no flags.json" in out
assert row(out, "autocommit") == ["off", "local", "core"]
print("ok  a clone without flags.json falls back to the installer-managed flags")
