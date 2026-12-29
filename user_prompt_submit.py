#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "python-dotenv",
#     "pymongo",
# ]
# ///

import argparse
import json
import os
import sys
from pathlib import Path
from datetime import datetime
try:
    from pymongo import MongoClient
except ImportError:
    MongoClient = None  # no mongo available

from utils.session_color import apply_session_color
from utils.omnispindle_db import omnispindle_user_db_name
from utils.injected_todos import load_shown, save_shown
from utils import session_store
from utils.session_title import DEFAULT_MODE as TITLE_DEFAULT, may_set_title

from utils.hook_env import load_hook_env
load_hook_env()  # only the hooks' own variables from the nearest .env

try:
    from utils.mqtt_publish import publish as post
except Exception:  # utils.mqtt_publish is stdlib-only; this guard is belt and braces
    def post(*a, **k): pass  # no broker available

DEVICE_NAME = os.getenv("DeNa", "macbook")
USER_PROMPT_TOPIC = f"status/{DEVICE_NAME}/claude/user_prompt"
# Prompt TEXT goes to the (anonymous) broker only when a machine opts in —
# meant for headless fleet boxes (the sentinel VM) whose session viewers want
# content, never as a default for interactive dev machines.
MQTT_CONTENT = os.getenv("CLAUDE_HOOKS_MQTT_CONTENT", "") == "1"

# Omnispindle project names derived from cwd path parts
_PROJECT_NAMES = {
    'omnispindle', 'inventorium', 'anathesmelt', 'swarmdesk',
    'swarmonomicon', 'todomill_projectorium', 'hammerspoon',
    'madness_interactive', 'chrome-devtools-mcp', 'lab',
}
# Workshop-wide parent dirs: a cwd may sit inside them, but they never name a repo.
_UMBRELLA_NAMES = {'madness_interactive', 'lab'}

# ── feature flags ──────────────────────────────────────────────────────────
from utils.flags import cfg as _cfg  # defaults: flags.json
# ───────────────────────────────────────────────────────────────────────────

def detect_project(cwd=None):
    """Derive Omnispindle project name from current working directory.

    The nearest enclosing git repo wins (its directory name, lowercased), so a
    repo missing from _PROJECT_NAMES no longer falls through to a parent that
    is listed (madnessDesktop used to resolve to 'madness_interactive').
    Claude worktrees under <repo>/.claude/worktrees/<name> resolve to <repo>.
    """
    cwd = Path(cwd or Path.cwd()).resolve()
    if '.claude' in cwd.parts:
        i = cwd.parts.index('.claude')
        if cwd.parts[i + 1:i + 2] == ('worktrees',):
            cwd = Path(*cwd.parts[:i])
    norm = lambda s: s.lower().replace('-', '_')
    for d in (cwd, *cwd.parents):
        if (d / '.git').exists() and d != Path.home():
            name = norm(d.name)
            if name in _PROJECT_NAMES:
                return name
            # A nested repo inside a known project (Anathesmelt/claude-prime/hooks)
            # belongs to that project; umbrella dirs never claim a repo.
            for a in d.parents:
                if norm(a.name) in _PROJECT_NAMES - _UMBRELLA_NAMES:
                    return norm(a.name)
            return name
    parts = [p.lower().replace('-', '_') for p in cwd.parts]
    for part in reversed(parts):
        if part in _PROJECT_NAMES:
            return part
    return cwd.name.lower().replace('-', '_')


def fetch_active_todos(project: str) -> list | None:
    """The user's active Omnispindle todos for this project, or None if unavailable."""
    db_name = omnispindle_user_db_name()
    if not db_name:
        return None
    try:
        mongo_uri = os.getenv('MONGODB_URI', 'mongodb://localhost:27017/')
        client = MongoClient(mongo_uri, serverSelectionTimeoutMS=2000)
        db = client[db_name]

        active = list(db['todos'].find(
            {'project': project, 'status': {'$in': ['pending', 'in_progress', 'blocked', 'initial']}},
            {'description': 1, 'priority': 1, 'status': 1, 'id': 1, '_id': 0},
            limit=8
        ))
        client.close()
        return active
    except Exception:
        return None


_GONE = 'no-longer-active'


def _todo_line(t: dict, status_note: str | None = None) -> str:
    pri = t.get('priority', 'Medium')
    status = t.get('status', 'pending')
    desc = t.get('description', '')[:100]
    if status_note:
        status_tag = f" ({status_note})"
    else:
        status_tag = f" ({status})" if status not in ('pending', 'initial') else ''
    return f"• [{pri}]{status_tag} {desc}"


def fetch_omnispindle_context(project: str, session_id: str) -> str | None:
    """Compact todo context for this prompt, sending each todo once per session.

    The first prompt gets the active todos. Later prompts get only todos not
    shown yet, todos whose status changed, and a line for shown todos that are
    no longer active; nothing at all when nothing changed.
    """
    active = fetch_active_todos(project)
    if active is None:
        return None

    shown = load_shown(session_id, project)
    first = not shown
    lines = []
    remembered = dict(shown)
    in_list = set()
    for t in active:
        todo_id = t.get('id')
        if not todo_id:
            continue
        in_list.add(todo_id)
        status = t.get('status', 'pending')
        before = shown.get(todo_id, {}).get('status')
        if before is None or before == _GONE:
            lines.append(_todo_line(t))
        elif before != status:
            lines.append(_todo_line(t, f"{before} → {status}"))
        remembered[todo_id] = {'status': status, 'description': t.get('description', '')[:100]}

    # Report a todo leaving the list once, then remember it as gone so a
    # later return counts as new.
    gone = []
    for todo_id, entry in shown.items():
        if todo_id not in in_list and entry.get('status') != _GONE:
            gone.append(entry.get('description', ''))
            remembered[todo_id] = {**entry, 'status': _GONE}

    save_shown(session_id, project, remembered)
    if not lines and not gone:
        return None

    if first:
        header = f"[{project} todos — {len(lines)} active]"
    else:
        header = f"[{project} todos — changes since last shown]"
    out = [header] + lines
    if gone:
        out.append("No longer in the active list: " + "; ".join(d[:60] for d in gone[:5]))
    return '\n'.join(out)


def get_mongo_client():
    """Get MongoDB client with configurable URI."""
    if MongoClient is None:
        return None
    mongo_uri = os.getenv('CLAUDE_MONGO_URI', 'mongodb://localhost:27017/')
    return MongoClient(mongo_uri)

def get_database_name():
    """Generate database name from project directory name."""
    # Use just the project directory name (last part of path)
    project_name = Path.cwd().name
    # Sanitize for MongoDB (remove special chars)
    safe_name = project_name.replace('.', '_').replace('-', '_')
    return f"claudehooks_{safe_name}"

def log_user_prompt(session_id, input_data):
    """Log user prompt to MongoDB."""
    try:
        client = get_mongo_client()
        db_name = get_database_name()
        db = client[db_name]
        collection = db['user_prompt']

        document = {
            'session_id': session_id,
            'prompt': input_data.get('prompt'),
            'timestamp': datetime.utcnow(),
            'full_data': input_data
        }

        collection.insert_one(document)
        client.close()
    except Exception:
        # Fail silently if MongoDB is not available
        pass


# Legacy function removed - now handled by manage_session_data


def manage_session_data(session_id, prompt, name_agent=False):
    """Manage session data in the new JSON structure."""
    import subprocess

    # Always write to the shared store; read a legacy cwd-relative file once so
    # sessions started before the move keep their agent name.
    session_file = session_store.session_file(session_id)
    existing = session_store.existing_session_file(session_id)

    if existing:
        try:
            with open(existing, 'r') as f:
                session_data = json.load(f)
        except (json.JSONDecodeError, ValueError):
            session_data = {"session_id": session_id, "prompts": []}
    else:
        session_data = {"session_id": session_id, "prompts": []}

    # Add the new prompt
    session_data["prompts"].append(prompt)

    # Generate agent name if requested and not already present
    if name_agent and "agent_name" not in session_data:
        # Resolve helpers next to this hook — cwd is the user's project, not the clone.
        llm_dir = Path(__file__).parent / "utils" / "llm"
        # Try Ollama first (preferred)
        try:
            result = subprocess.run(
                ["uv", "run", str(llm_dir / "ollama.py"), "--agent-name"],
                capture_output=True,
                text=True,
                timeout=5  # Shorter timeout for local Ollama
            )

            if result.returncode == 0 and result.stdout.strip():
                agent_name = result.stdout.strip()
                # Check if it's a valid name (not an error message)
                if len(agent_name.split()) == 1 and agent_name.isalnum():
                    session_data["agent_name"] = agent_name
                else:
                    raise Exception("Invalid name from Ollama")
        except Exception:
            # Fall back to Anthropic if Ollama fails
            try:
                result = subprocess.run(
                    ["uv", "run", str(llm_dir / "anth.py"), "--agent-name"],
                    capture_output=True,
                    text=True,
                    timeout=10
                )

                if result.returncode == 0 and result.stdout.strip():
                    agent_name = result.stdout.strip()
                    # Validate the name
                    if len(agent_name.split()) == 1 and agent_name.isalnum():
                        session_data["agent_name"] = agent_name
            except Exception:
                # If both fail, don't block the prompt
                pass

    # Save the updated session data
    try:
        session_file.parent.mkdir(parents=True, exist_ok=True)
        with open(session_file, 'w') as f:
            json.dump(session_data, f, indent=2)
    except Exception:
        # Silently fail if we can't write the file
        pass

    return session_data


def validate_prompt(prompt):
    """
    Validate the user prompt for security or policy violations.
    Returns tuple (is_valid, reason).
    """
    # Example validation rules (customize as needed)
    blocked_patterns = [
        # Add any patterns you want to block
        # Example: ('rm -rf /', 'Dangerous command detected'),
    ]

    prompt_lower = prompt.lower()

    for pattern, reason in blocked_patterns:
        if pattern.lower() in prompt_lower:
            return False, reason

    return True, None


def main():
    try:
        # Parse command line arguments
        parser = argparse.ArgumentParser()
        parser.add_argument('--validate', action='store_true',
                          help='Enable prompt validation')
        parser.add_argument('--log-only', action='store_true',
                          help='Only log prompts, no validation or blocking')
        parser.add_argument('--store-last-prompt', action='store_true',
                          help='Store the last prompt for status line display')
        parser.add_argument('--name-agent', action='store_true',
                          help='Generate an agent name for the session')
        parser.add_argument('--inject-context', action='store_true',
                          help='Inject active Omnispindle todos as additionalContext')
        args = parser.parse_args()

        # Read JSON input from stdin
        input_data = json.loads(sys.stdin.read())

        # Extract session_id and prompt
        session_id = input_data.get('session_id', 'unknown')
        prompt = input_data.get('prompt', '')

        # Log the user prompt
        if _cfg('mongo_logging'):
            log_user_prompt(session_id, input_data)

        # Opt-in MQTT publish of the prompt head, so fleet session viewers
        # (Sentinel Agents grid, MadQTT) can show WHAT a session was asked.
        if MQTT_CONTENT and _cfg('session_mqtt'):
            try:
                post(topic=USER_PROMPT_TOPIC, payload=json.dumps({
                    'session_id': session_id,
                    'cwd': str(Path.cwd()),
                    'timestamp': datetime.utcnow().isoformat(),
                    'prompt': str(prompt)[:400],
                }), retain=False)
            except Exception:
                pass  # telemetry must never block the prompt

        # Retry session color each prompt: the transcript / job state.json may not
        # exist yet at SessionStart. Idempotent, and a user /color always wins.
        if _cfg('session_color'):
            apply_session_color(input_data)

        # Manage session data with JSON structure
        session_data = None
        if args.store_last_prompt or args.name_agent:
            session_data = manage_session_data(session_id, prompt, name_agent=args.name_agent)

        # Validate prompt if requested and not in log-only mode
        if args.validate and not args.log_only:
            is_valid, reason = validate_prompt(prompt)
            if not is_valid:
                # Exit code 2 blocks the prompt with error message
                print(f"Prompt blocked: {reason}", file=sys.stderr)
                sys.exit(2)

        # Build a single hookSpecificOutput combining the upgraded session title
        # (full UUID + descriptive slug) and any injected context.
        hook_output = {"hookEventName": "UserPromptSubmit"}

        if args.name_agent and session_data and session_data.get("agent_name"):
            title = f"{session_id} · {session_data['agent_name']}"
            if may_set_title(_cfg('session_title', TITLE_DEFAULT),
                             input_data.get('transcript_path'), session_id, title):
                hook_output["sessionTitle"] = title

        contexts = []
        if args.inject_context and _cfg('context_injection'):
            project = detect_project()
            context = fetch_omnispindle_context(project, session_id)
            if context:
                contexts.append(context)

        # Other sessions live in the same repos. Presence is recorded even
        # without --inject-context, so this session stays visible to them;
        # never with mongo_logging off, which keeps prompts out of Mongo.
        if _cfg('session_neighbors') and _cfg('mongo_logging'):
            try:
                from utils import neighbors
                block = neighbors.prompt_context(input_data, inject=args.inject_context)
                if block:
                    contexts.append(block)
            except Exception:
                pass

        if contexts:
            hook_output["additionalContext"] = "\n\n".join(contexts)

        # Only emit when we have something beyond the bare event name
        if len(hook_output) > 1:
            print(json.dumps({"hookSpecificOutput": hook_output}))

        # Success - prompt will be processed
        sys.exit(0)

    except json.JSONDecodeError:
        # Handle JSON decode errors gracefully
        sys.exit(0)
    except Exception:
        # Handle any other errors gracefully
        sys.exit(0)


if __name__ == '__main__':
    main()
