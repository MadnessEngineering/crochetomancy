"""The hooks take only their own variables from a .env, and the list can't drift.

Run: uv run --python 3.12 --with pymongo --with python-dotenv python tests/test_hook_env.py
"""

import importlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOOKS))

import utils.hook_env as he  # noqa: E402

# ── loads the nearest .env, only KEYS, never overriding ─────────────────────
root = Path(tempfile.mkdtemp())
(root / "a" / "b").mkdir(parents=True)
(root / ".env").write_text(
    "email=dan@example.invalid\nuser_id=42\npassword=hunter2\n"
    "MONGODB_DB=from_file\nANTHROPIC_API_KEY=from_file\nexport DeNa=filebox\n"
)
for k in ("MONGODB_DB", "DeNa", "password", "email", "user_id"):
    os.environ.pop(k, None)
os.environ["ANTHROPIC_API_KEY"] = "already-set"

assert he.find_env_file(root / "a" / "b") == str(root / ".env")
loaded = he.load_hook_env(root / "a" / "b")
assert loaded == ["DeNa", "MONGODB_DB"], loaded
assert os.environ["MONGODB_DB"] == "from_file" and os.environ["DeNa"] == "filebox"
assert os.environ["ANTHROPIC_API_KEY"] == "already-set"
assert not {"password", "email", "user_id"} & set(os.environ), "foreign keys loaded"
print("ok  nearest .env: only the hooks' keys, existing values win, export lines read")

nearer = root / "a" / ".env"
nearer.write_text("MONGODB_URI=nearer\n")
os.environ.pop("MONGODB_URI", None)
assert he.load_hook_env(root / "a" / "b") == ["MONGODB_URI"]
assert os.environ["MONGODB_URI"] == "nearer"
print("ok  the first .env up the tree wins, as with load_dotenv")

empty = Path(tempfile.mkdtemp())
assert he.find_env_file(empty) in (None, *[str(p / ".env") for p in empty.parents])
print("ok  no .env: nothing to do")

# ── KEYS covers every variable the hooks read ────────────────────────────────
pattern = re.compile(r"(?:getenv|environ\.get)\(\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]"
                     r"|environ\[\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]\s*\]")
read = set()
files = [*HOOKS.glob("*.py"), *HOOKS.glob("utils/**/*.py")]
for path in files:
    for a, b in pattern.findall(path.read_text()):
        read.add(a or b)
missing = read - he.KEYS - he.FROM_CLIENT_ONLY
assert not missing, f"hooks read these but utils/hook_env.KEYS doesn't list them: {sorted(missing)}"
print(f"ok  KEYS covers all {len(read)} variables the hooks read")

# ── nothing calls the old bare load_dotenv() any more ───────────────────────
bare = [str(p.relative_to(HOOKS)) for p in files
        if p.name != "hook_env.py" and re.search(r"\bload_dotenv\s*\(", p.read_text())]
assert not bare, f"bare load_dotenv() still called in {bare}"
print("ok  no hook or helper calls load_dotenv() itself")

# ── every hook imports cleanly with the helper (module code only, no main) ──
hooks = sorted(p.stem for p in HOOKS.glob("*.py") if "load_hook_env" in p.read_text())
for name in hooks:
    importlib.import_module(name)
print(f"ok  {len(hooks)} hooks import with the helper")

# ── the helper scripts find utils.hook_env from their own folder ────────────
for script in sorted(HOOKS.glob("utils/*/*.py")):
    text = script.read_text()
    if "load_hook_env" not in text:
        continue
    head = text.split("from utils.hook_env import load_hook_env", 1)[0]
    head_lines = [line for line in head.splitlines() if line.startswith(("import ", "sys.path"))]
    probe = "\n".join(head_lines + ["from utils.hook_env import load_hook_env",
                                    "print(load_hook_env.__module__)"])
    r = subprocess.run([sys.executable, "-c", probe.replace("__file__", repr(str(script)))],
                       capture_output=True, text=True, cwd=tempfile.mkdtemp())
    assert r.returncode == 0 and r.stdout.strip() == "utils.hook_env", (script.name, r.stderr)
print("ok  utils/llm and utils/tts scripts resolve utils.hook_env from any cwd")
