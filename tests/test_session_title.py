"""The session-title policy never clobbers a title set elsewhere unless told to.

Run: uv run --python 3.12 --with pymongo --with python-dotenv python tests/test_session_title.py
"""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOOKS))

from utils.session_title import current_titles, may_set_title, title_mode  # noqa: E402

SID = "025a3177-183b-4b2d-8fff-f87f2852d1e2"
tmp = Path(tempfile.mkdtemp())


def transcript(name, *entries):
    path = tmp / f"{name}.jsonl"
    lines = [json.dumps({"type": "user", "message": {"content": "hi"}})]
    for kind, value in entries:
        key = "customTitle" if kind == "custom-title" else "aiTitle"
        lines.append(json.dumps({"type": kind, key: value, "sessionId": SID}))
    path.write_text("\n".join(lines) + "\n")
    return str(path)


assert title_mode(None) == "once"
assert title_mode("bogus") == "once"
assert title_mode(False) == title_mode("off") == "off"
assert title_mode(True) == title_mode("always") == "always"
print("ok  mode parsing: missing/unknown → once, bools map to off/always")

fresh = str(tmp / "missing.jsonl")
renamed = transcript("renamed", ("custom-title", SID), ("custom-title", "tasker 2"))
ours = transcript("ours", ("custom-title", SID), ("ai-title", "landing page mobile rendering"))
ai_only = transcript("ai", ("ai-title", "landing page mobile rendering"))

assert current_titles(fresh) == (None, None)
assert current_titles(renamed) == ("tasker 2", None)
assert current_titles(ours) == (SID, "landing page mobile rendering")
print("ok  last custom-title / ai-title wins; missing transcript reads untitled")

assert may_set_title("once", fresh, SID, SID)
assert not may_set_title("once", renamed, SID, SID), "clobbered a rename"
assert not may_set_title("once", ai_only, SID, SID), "clobbered the ai-title"
assert not may_set_title("once", ours, SID, SID), "re-stamped an identical title"
assert may_set_title("once", ours, SID, f"{SID} · Gearwright"), "blocked our own slug upgrade"
assert not may_set_title("once", renamed, SID, f"{SID} · Gearwright")
print("ok  once: titles fresh sessions, upgrades its own UUID, never replaces others")

assert not may_set_title("off", fresh, SID, SID)
assert may_set_title("always", renamed, SID, SID)
print("ok  off never titles; always restores the old clobbering behavior")


# Drive session_start.main() with every side effect stubbed out.
spec = importlib.util.spec_from_file_location("ss", HOOKS / "session_start.py")
ss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ss)
for name in ("refresh_hooks_config", "maybe_pull_main", "post", "log_session_start",
             "publish_retained_topic", "save_git_context_file", "apply_session_color",
             "open_fork_window", "clear_shown"):
    setattr(ss, name, lambda *a, **k: None)
ss.build_todo_context = lambda *a, **k: ""
ss.build_git_context_payload = lambda *a, **k: {}
ss.read_cached_agent_name = lambda sid: None


def run_start(mode, transcript_path, source="resume"):
    cfg = {"session_title": mode, "session_mqtt": False, "mongo_logging": False,
           "auto_pull_main": False, "session_color": False, "fork_warp_window": False}
    ss._cfg = lambda key, default=True: cfg.get(key, default)
    payload = {"session_id": SID, "source": source, "transcript_path": transcript_path}
    sys.stdin = io.StringIO(json.dumps(payload))
    sys.argv = ["session_start.py"]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            ss.main()
        except SystemExit:
            pass
    return json.loads(out.getvalue().strip().splitlines()[0])["hookSpecificOutput"]


assert run_start("once", fresh, "startup").get("sessionTitle") == SID
assert "sessionTitle" not in run_start("once", renamed)
assert "sessionTitle" not in run_start("off", fresh, "startup")
assert run_start("always", renamed).get("sessionTitle") == SID
print("ok  session_start.main emits sessionTitle only when the policy allows")
