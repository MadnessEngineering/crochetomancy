"""Which other Claude sessions are working in the same repos as this one.

Sessions that share a working tree can't see each other, so one often redoes
work another just finished. The hooks keep a small presence record per
session in one local Mongo collection, and the prompt hook reads it back to
tell the session who else is live in its repos.

The per-project hook logs (claudehooks_<cwd name>) can't answer this: a
session started at the lab root logs its Inventorium edits to a different
database than a session started in Inventorium.

Collection: CLAUDE_MONGO_URI (default localhost) / claude_presence / sessions,
one document per session:

  _id        session id
  cwd, repo  where the session runs; repo is the nearest git top-level
  last_seen  last tool call or prompt (naive UTC, like the other hook logs)
  prompt     head of the last prompt, prompt_at when it was sent
  files      the last 20 edits: {path, repo, at}

A TTL index drops a session 7 days after it was last seen. Gated by the
`session_neighbors` switch. Every function fails silently: presence must
never block a tool call or a prompt.

Python 3.8 safe: pre_tool_use.py's script header allows it.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

DB_NAME = os.getenv("CLAUDE_PRESENCE_DB", "claude_presence")  # tests point this elsewhere
COLLECTION = "sessions"
WINDOW_MINUTES = 30          # a session counts as live this long after its last call
MAX_NEIGHBORS = 3
MAX_FILES = 4                # files listed per neighbor
KEEP_FILES = 20              # edits kept per session
TTL_SECONDS = 7 * 24 * 3600
PROMPT_HEAD = 100
EDIT_TOOLS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path",
              "NotebookEdit": "notebook_path"}
MEMORY_KEY = "@neighbors"    # key in the injected-todos memory (utils/injected_todos.py)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _client():
    from pymongo import MongoClient
    uri = os.getenv("CLAUDE_MONGO_URI", "mongodb://localhost:27017/")
    return MongoClient(uri, serverSelectionTimeoutMS=500, socketTimeoutMS=1000,
                       connectTimeoutMS=500)


def _sessions(client):
    return client[DB_NAME][COLLECTION]


def repo_root(path) -> str | None:
    """The nearest enclosing git top-level of `path` (a .git dir or file, so
    submodules count as their own repo), or None. A Claude worktree under
    <repo>/.claude/worktrees/<name> resolves to <repo>: same project, same
    work to duplicate."""
    try:
        p = Path(path).expanduser()
        if not p.is_absolute():
            return None
        parts = p.parts
        if ".claude" in parts:
            i = parts.index(".claude")
            if parts[i + 1:i + 2] == ("worktrees",):
                p = Path(*parts[:i])
        home = Path.home()
        for d in (p, *p.parents):
            if d == home or d == d.parent:
                break
            if (d / ".git").exists():
                return str(d)
    except Exception:
        pass
    return None


def prompt_head(prompt) -> str:
    text = re.sub(r"\s+", " ", str(prompt or "")).strip()
    return text if len(text) <= PROMPT_HEAD else text[:PROMPT_HEAD - 1].rstrip() + "…"


def _touch(client, session_id, cwd, now, extra_set=None, push_file=None):
    update = {"$set": {"cwd": cwd, "repo": repo_root(cwd), "last_seen": now, **(extra_set or {})}}
    if push_file:
        update["$push"] = {"files": {"$each": [push_file], "$slice": -KEEP_FILES}}
    result = _sessions(client).update_one({"_id": session_id}, update, upsert=True)
    if result.upserted_id is not None:
        # First record of a session: make sure old sessions expire.
        _sessions(client).create_index("last_seen", expireAfterSeconds=TTL_SECONDS)


def record_tool(input_data: dict, now: datetime | None = None) -> None:
    """Pre-tool: mark the session live, and remember the file if it's an edit."""
    session_id = input_data.get("session_id")
    if not session_id:
        return
    now = now or _now()
    cwd = input_data.get("cwd") or os.getcwd()
    push = None
    key = EDIT_TOOLS.get(input_data.get("tool_name", ""))
    if key:
        path = (input_data.get("tool_input") or {}).get(key)
        if path:
            path = str(Path(cwd, path)) if not os.path.isabs(path) else path
            push = {"path": path, "repo": repo_root(path), "at": now}
    client = None
    try:
        client = _client()
        _touch(client, session_id, cwd, now, push_file=push)
    except Exception:
        pass
    finally:
        if client is not None:
            client.close()


def _my_repos(cwd, me_doc, now) -> list:
    repos = {repo_root(cwd)}
    since = now - timedelta(minutes=WINDOW_MINUTES * 4)
    for f in (me_doc or {}).get("files") or []:
        if f.get("at") and f["at"] >= since:
            repos.add(f.get("repo"))
    repos.discard(None)
    return sorted(repos)


def _ago(then, now) -> str:
    minutes = int((now - then).total_seconds() // 60)
    return "just now" if minutes < 1 else f"{minutes}m ago"


def _edited(doc, my_repos) -> list:
    """Files the neighbor edited inside my repos, newest first, deduplicated,
    as paths relative to their repo."""
    seen, out = set(), []
    for f in reversed(doc.get("files") or []):
        path, repo = f.get("path"), f.get("repo")
        if not path or repo not in my_repos or path in seen:
            continue
        seen.add(path)
        rel = os.path.relpath(path, repo) if repo else path
        out.append(rel if len(my_repos) == 1 else f"{Path(repo).name}/{rel}")
    return out


def _signature(doc, edited) -> str:
    return f"{doc.get('prompt_at')}|{'|'.join(sorted(edited))}"


def _line(doc, edited, now) -> str:
    where = Path(doc.get("cwd") or "?").name
    parts = [f"• {str(doc['_id'])[:8]} · {_ago(doc['last_seen'], now)} · in {where}"]
    if doc.get("prompt"):
        parts.append(f"asked “{doc['prompt']}”")
    if edited:
        more = f" +{len(edited) - MAX_FILES} more" if len(edited) > MAX_FILES else ""
        parts.append("edited " + ", ".join(edited[:MAX_FILES]) + more)
    else:
        parts.append("no Edit/Write calls")  # edits made through Bash aren't seen
    return " · ".join(parts)


def find_neighbors(client, session_id, cwd, now) -> tuple:
    """(neighbor docs, my repos): other sessions live in the last
    WINDOW_MINUTES whose cwd repo or recent edits share a repo with mine."""
    coll = _sessions(client)
    me = coll.find_one({"_id": session_id}, {"files": 1})
    repos = _my_repos(cwd, me, now)
    if not repos:
        return [], repos
    docs = list(coll.find({
        "_id": {"$ne": session_id},
        "last_seen": {"$gte": now - timedelta(minutes=WINDOW_MINUTES)},
        "$or": [{"repo": {"$in": repos}}, {"files.repo": {"$in": repos}}],
    }).sort("last_seen", -1).limit(MAX_NEIGHBORS))
    return docs, repos


def format_block(docs, repos, now, shown) -> tuple:
    """(text or None, updated memory). Lists a neighbor the first time it's
    seen and again when its prompt or its edits in my repos change."""
    lines, remembered = [], dict(shown)
    for doc in docs:
        edited = _edited(doc, repos)
        sig = _signature(doc, edited)
        sid = str(doc["_id"])
        if shown.get(sid) != sig:
            lines.append(_line(doc, edited, now))
        remembered[sid] = sig
    if not lines:
        return None, remembered
    names = ", ".join(Path(r).name for r in repos)
    if shown:
        header = f"[Other Claude sessions in {names}: changes since last shown]"
    else:
        header = f"[Other Claude sessions live in {names} in the last {WINDOW_MINUTES} min]"
    footer = "They share this working tree: check git status / git log before redoing their work."
    return "\n".join([header, *lines, footer]), remembered


def prompt_context(input_data: dict, inject: bool, now: datetime | None = None) -> str | None:
    """Prompt hook: record this prompt, then (if `inject`) return the
    neighbors block for additionalContext, or None when nothing is new."""
    session_id = input_data.get("session_id")
    if not session_id:
        return None
    now = now or _now()
    cwd = input_data.get("cwd") or os.getcwd()
    client = None
    try:
        client = _client()
        _touch(client, session_id, cwd, now,
               extra_set={"prompt": prompt_head(input_data.get("prompt")), "prompt_at": now})
        if not inject:
            return None
        docs, repos = find_neighbors(client, session_id, cwd, now)
        from utils.injected_todos import load_shown, save_shown
        shown = load_shown(session_id, MEMORY_KEY)
        text, remembered = format_block(docs, repos, now, shown)
        if remembered != shown:
            save_shown(session_id, MEMORY_KEY, remembered)
        return text
    except Exception:
        return None
    finally:
        if client is not None:
            client.close()
