"""Neighbors block: other sessions live in the same repos, recorded and read back.

Unit checks need nothing; the presence checks need a reachable mongod at
CLAUDE_MONGO_URI (default localhost) and use a throwaway database, dropped at
the end. The last part runs the real hook scripts as two sessions in a
scratch repo.

Run: uv run --python 3.12 --with pymongo --with python-dotenv python tests/test_neighbors.py
"""

import json
import os
import subprocess
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOOKS))

TEST_DB = f"claude_presence_test_{os.getpid()}"
os.environ["CLAUDE_PRESENCE_DB"] = TEST_DB

import utils.injected_todos as memory  # noqa: E402
import utils.neighbors as nb  # noqa: E402

memory._DIR = Path(tempfile.mkdtemp()) / "injected"
nb.MARKER_DIR = Path(tempfile.mkdtemp())
root = Path(tempfile.mkdtemp()).resolve()


def mkrepo(path, git_file=False):
    path.mkdir(parents=True, exist_ok=True)
    if git_file:
        (path / ".git").write_text("gitdir: elsewhere\n")
    else:
        (path / ".git").mkdir(exist_ok=True)
    return path


# ── repo_root ───────────────────────────────────────────────────────────────
lab = mkrepo(root / "lab")
inv = mkrepo(lab / "inv", git_file=True)          # a submodule of the lab
other = mkrepo(root / "other")
mkrepo(inv / ".claude" / "worktrees" / "w1", git_file=True)

assert nb.repo_root(inv / "src" / "a.py") == str(inv)
assert nb.repo_root(lab / "README.md") == str(lab)
assert nb.repo_root(inv / ".claude" / "worktrees" / "w1" / "x.py") == str(inv)
assert nb.repo_root(Path(tempfile.mkdtemp()) / "loose.txt") is None
assert nb.repo_root("relative/path.py") is None
print("ok  repo_root: submodules are their own repo, worktrees fold into theirs")

assert nb.prompt_head("  fix\n\n the   chips ") == "fix the chips"
long = nb.prompt_head("x" * 300)
assert len(long) == nb.PROMPT_HEAD and long.endswith("…")
print("ok  prompt_head collapses whitespace and truncates")

# ── presence, against a throwaway database ───────────────────────────────────
try:
    client = nb._client()
    client.admin.command("ping")
except Exception as e:  # noqa: BLE001
    print(f"skip  presence checks: no mongod ({e.__class__.__name__})")
    sys.exit(0)

try:
    t0 = nb._now()
    at = lambda minutes: t0 + timedelta(minutes=minutes)  # noqa: E731

    def tool(sid, cwd, path=None, minute=0, name="Edit"):
        nb.record_tool({"session_id": sid, "cwd": str(cwd), "tool_name": name,
                        "tool_input": {"file_path": str(path)} if path else {}}, now=at(minute))

    def prompt(sid, cwd, text, minute, inject=True):
        return nb.prompt_context({"session_id": sid, "cwd": str(cwd), "prompt": text},
                                 inject=inject, now=at(minute))

    # A works in inv; the lab-root session edits inv from outside; C is in
    # another repo; OLD was in inv but went quiet 45 minutes ago.
    prompt("aaaa1111-a", inv, "fix the chip   size on queue cards", 0)
    tool("aaaa1111-a", inv, inv / "src" / "one.py", 1)
    tool("aaaa1111-a", inv, inv / "src" / "two.py", 2)
    tool("aaaa1111-a", inv, inv / "src" / "one.py", 3)          # repeat: listed once
    prompt("1ab1ab00-l", lab, "bump the submodule", 2)
    tool("1ab1ab00-l", lab, "inv/src/three.py", 4)             # relative to cwd
    prompt("cccc3333-c", other, "unrelated", 4)
    tool("cccc3333-c", other, other / "z.py", 5)
    prompt("01d01d00-o", inv, "stale work", -45)

    block = prompt("bbbb2222-b", inv, "add a chip test", 10)
    lines = block.splitlines()
    assert lines[0] == "[Other Claude sessions live in inv in the last 30 min]", lines[0]
    assert len(lines) == 4, block                                # header, 2 sessions, footer
    assert lines[1].startswith("• 1ab1ab00 · 6m ago · in lab · asked “bump the submodule”"), lines[1]
    assert lines[1].endswith("edited src/three.py"), lines[1]
    assert lines[2] == ("• aaaa1111 · 7m ago · in inv · asked “fix the chip size on queue cards”"
                        " · edited src/one.py, src/two.py"), lines[2]
    assert "cccc3333" not in block and "01d01d00" not in block
    print("ok  first prompt lists live sessions sharing the repo, not others or stale ones")

    assert prompt("bbbb2222-b", inv, "and another", 11) is None
    print("ok  nothing changed: nothing injected")

    tool("aaaa1111-a", inv, inv / "src" / "four.py", 12)
    tool("aaaa1111-a", inv, name="Read", minute=12)            # not an edit
    block = prompt("bbbb2222-b", inv, "next", 13)
    lines = block.splitlines()
    assert lines[0] == "[Other Claude sessions in inv: changes since last shown]", lines[0]
    assert len(lines) == 3 and lines[1].startswith("• aaaa1111 · 1m ago"), block
    assert lines[1].endswith("edited src/four.py, src/one.py, src/two.py"), lines[1]
    print("ok  a neighbor's new edit is shown again; unchanged neighbors are not")

    # The lab-root session's repos are the lab and inv (its recent edit), so
    # it sees the inv sessions, with repo-prefixed paths.
    block = prompt("1ab1ab00-l", lab, "status?", 14)
    assert "live in lab, inv " in block.splitlines()[0], block
    assert "aaaa1111" in block and "bbbb2222" in block and "cccc3333" not in block, block
    assert "edited inv/src/four.py" in block, block
    print("ok  a lab-root session sees sessions in the submodules it edits")

    assert prompt("cccc3333-c", other, "x", 15, inject=False) is None
    doc = client[TEST_DB][nb.COLLECTION].find_one({"_id": "cccc3333-c"})
    assert doc["prompt"] == "x" and doc["repo"] == str(other)
    ttl = [i for i in client[TEST_DB][nb.COLLECTION].list_indexes() if "expireAfterSeconds" in i]
    assert ttl and ttl[0]["expireAfterSeconds"] == nb.TTL_SECONDS
    print("ok  without --inject-context the prompt is still recorded; TTL index set")

    for _ in range(nb.KEEP_FILES + 5):
        tool("cccc3333-c", other, other / "z.py", 16)
    doc = client[TEST_DB][nb.COLLECTION].find_one({"_id": "cccc3333-c"})
    assert len(doc["files"]) == nb.KEEP_FILES
    print(f"ok  edits capped at {nb.KEEP_FILES} per session")

    # ── tunable switches (madctl flags), at minute 30+ ──────────────────────
    # Last seen so far: A 12, B 13, lab 14, C 16 (other repo).
    real_cfg, overrides = nb._cfg, {}
    nb._cfg = lambda key, default=True: overrides.get(key, default)
    coll = client[TEST_DB][nb.COLLECTION]
    try:
        overrides.update(neighbors_window_minutes=10)
        assert prompt("eeee5555-e", inv, "look around", 30) is None     # all 16+ min ago
        overrides.update(neighbors_window_minutes=20, neighbors_max=1)
        block = prompt("eeee5555-e", inv, "look again", 31)
        assert block.splitlines()[0].endswith("in the last 20 min]"), block
        assert len(block.splitlines()) == 3 and "• 1ab1ab00" in block, block   # newest only
        print("ok  neighbors_window_minutes and neighbors_max shape the block")

        overrides.update(neighbors_prompt_chars=0, neighbors_max=10, neighbors_window_minutes=30)
        prompt("ffff6666-f", inv, "very secret plans", 32)
        doc = coll.find_one({"_id": "ffff6666-f"})
        assert "prompt" not in doc and doc["prompt_at"], doc
        overrides.update(neighbors_prompt_chars=12)
        block = prompt("9999aaaa-g", inv, "a b c d e f g h i j k l m n", 33)
        assert len(coll.find_one({"_id": "9999aaaa-g"})["prompt"]) <= 12
        ffff = [line for line in block.splitlines() if "ffff6666" in line][0]
        assert "asked" not in ffff, ffff
        assert "asked “fix the chi…”" in block, block                  # stored 100, shown 12
        overrides.update(neighbors_prompt_chars=0)
        prompt("aaaa1111-a", inv, "new work", 34)                       # drops A's stored head
        assert "prompt" not in coll.find_one({"_id": "aaaa1111-a"})
        print("ok  neighbors_prompt_chars: 0 stores no prompt text and drops what was stored; lower trims")

        for raw, want in ((True, 30), ("x", 30), (None, 30), (-5, 1), (99999, 1440), (45, 45)):
            overrides["neighbors_window_minutes"] = raw
            assert nb.settings()["window"] == want, (raw, nb.settings())
        print("ok  bad switch values fall back to the default; out-of-range ones are clamped")
    finally:
        nb._cfg = real_cfg

    # ── unreachable mongod: one timeout, then skipped for the backoff ────────
    import time
    os.environ["CLAUDE_MONGO_URI"] = "mongodb://127.0.0.1:1/"   # nothing listens on port 1
    try:
        t = time.perf_counter()
        tool("dddd4444-d", other, other / "y.py", 17)
        first = time.perf_counter() - t
        assert nb._marker(nb._uri()).exists(), "no backoff marker after a failed connect"
        t = time.perf_counter()
        for _ in range(5):
            tool("dddd4444-d", other, other / "y.py", 17)
            assert prompt("dddd4444-d", other, "x", 17) is None
        rest = (time.perf_counter() - t) / 10
        assert rest < 0.05, f"backoff not honored: {rest * 1000:.0f} ms per call"
    finally:
        del os.environ["CLAUDE_MONGO_URI"]
    assert nb._marker(nb._uri()) != nb._marker("mongodb://127.0.0.1:1/")  # per URI
    print(f"ok  unreachable mongod: first call {first * 1000:.0f} ms, then {rest * 1000:.1f} ms while backed off")

    # ── the real hook scripts, as two sessions in a scratch repo ────────────
    # A throwaway HOME, so the hooks read default switches and keep their
    # memory and markers out of the real ~/.claude and ~/.cache.
    scratch = mkrepo(root / "scratchrepo")
    fake_home = Path(tempfile.mkdtemp())
    env = {**os.environ, "CLAUDE_PRESENCE_DB": TEST_DB, "HOME": str(fake_home)}

    def hook(script, payload, *args):
        r = subprocess.run([sys.executable, str(HOOKS / script), *args], input=json.dumps(payload),
                           capture_output=True, text=True, cwd=scratch, env=env, timeout=60)
        assert r.returncode == 0, (script, r.returncode, r.stderr)
        return r.stdout

    hook("user_prompt_submit.py", {"session_id": "e2e-one", "cwd": str(scratch),
                                   "prompt": "write the parser"}, "--inject-context")
    hook("pre_tool_use.py", {"session_id": "e2e-one", "cwd": str(scratch), "tool_name": "Write",
                             "tool_input": {"file_path": str(scratch / "parser.py")}})
    out = hook("user_prompt_submit.py", {"session_id": "e2e-two", "cwd": str(scratch),
                                         "prompt": "write a parser"}, "--inject-context")
    ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert "• e2e-one · just now · in scratchrepo · asked “write the parser” · edited parser.py" in ctx, ctx
    print("ok  hook scripts: session two's prompt is told session one is writing parser.py")

    # The viewer shows the same thing and changes nothing.
    memory_dir = fake_home / ".cache" / "claude-hooks" / "injected"
    before = {p.name: p.read_bytes() for p in memory_dir.glob("*.json")}
    docs_before = list(client[TEST_DB][nb.COLLECTION].find({"_id": {"$regex": "^e2e-"}}))
    out = hook("show_neighbors.py", {}, "e2e-")
    assert "neighbors_window_minutes   30     default" in out, out
    two = out.split("\ne2e-two ")[1]
    assert "already shown these sessions" in two.splitlines()[1], out
    full = hook("show_neighbors.py", {}, "e2e-two", "--full")
    assert "• e2e-one · " in full and "edited parser.py" in full, full
    assert {p.name: p.read_bytes() for p in memory_dir.glob("*.json")} == before
    assert list(client[TEST_DB][nb.COLLECTION].find({"_id": {"$regex": "^e2e-"}})) == docs_before
    print("ok  show_neighbors.py: next block per session, --full, and it writes nothing")

    # mongo_logging off (madnessDesktop's seed) means no presence at all.
    (fake_home / ".claude").mkdir(exist_ok=True)
    (fake_home / ".claude" / "hooks_config.json").write_text(json.dumps({"mongo_logging": False}))
    hook("user_prompt_submit.py", {"session_id": "e2e-gated", "cwd": str(scratch),
                                   "prompt": "secret plans"}, "--inject-context")
    hook("pre_tool_use.py", {"session_id": "e2e-gated", "cwd": str(scratch), "tool_name": "Write",
                             "tool_input": {"file_path": str(scratch / "plans.py")}})
    assert client[TEST_DB][nb.COLLECTION].find_one({"_id": "e2e-gated"}) is None
    print("ok  hook scripts: with mongo_logging off, nothing is written to presence")
finally:
    client.drop_database(TEST_DB)
    client.drop_database("claudehooks_scratchrepo")  # mongo_logging's per-cwd log of the e2e run
    client.close()
