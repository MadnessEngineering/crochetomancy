"""The hooks' own settings from a .env file, and nothing else from it.

The hooks used to call python-dotenv's load_dotenv() bare. That walks up
from the calling file's folder and loads the first .env it finds, whole.
From the lab clone that file is ~/lab/.env, whose email, user_id and
password no hook reads, so every hook process, and every child it starts
(git, uv, ollama), carried a password in its environment.

load_hook_env() searches the same way (from the hooks folder up to /, the
first .env wins) but sets only the variables in KEYS, and never one that is
already set, as load_dotenv(override=False) did. On an install in
~/.claude/hooks the search still reaches ~/.env, so an API key kept there
keeps working.

tests/test_hook_env.py fails when a hook reads an environment variable that
isn't in KEYS (or in FROM_CLIENT_ONLY), so the list can't drift.

Stdlib only apart from python-dotenv, which stays optional: without it,
nothing is loaded, as before. Python 3.8 safe.
"""

import os

# Every variable the hooks and their helper scripts read with os.getenv /
# os.environ, plus the base URLs the Anthropic and OpenAI SDKs read themselves.
KEYS = frozenset({
    "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL",
    "OPENAI_API_KEY", "OPENAI_BASE_URL",
    "ELEVENLABS_API_KEY",
    "OLLAMA_MODEL", "ENGINEER_NAME",
    "MCP_USER_EMAIL", "OMNISPINDLE_DB", "OMNISPINDLE_DB_NAME",
    "MONGODB_URI", "MONGODB_DB", "CLAUDE_MONGO_URI", "CLAUDE_PRESENCE_DB",
    "DeNa", "MADNESS_MQTT_HOST", "MADNESS_MQTT_PORT", "CLAUDE_HOOKS_MQTT_CONTENT",
    "SEAT_OF_MADNESS",
})

# Read by the hooks, but set by the AI client: a .env must not redirect them.
FROM_CLIENT_ONLY = frozenset({"CLAUDE_CONFIG_DIR"})

HOOKS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def find_env_file(start=HOOKS_DIR):
    """The first .env from `start` up to the filesystem root, or None."""
    d = os.path.abspath(start)
    while True:
        candidate = os.path.join(d, ".env")
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def load_hook_env(start=HOOKS_DIR):
    """Set the KEYS found in the nearest .env that aren't already set.
    Returns the names it set. Never raises."""
    try:
        from dotenv import dotenv_values
    except ImportError:
        return []
    try:
        path = find_env_file(start)
        if not path:
            return []
        values = dotenv_values(path)
        loaded = []
        for key in sorted(KEYS):
            value = values.get(key)
            if value is not None and key not in os.environ:
                os.environ[key] = value
                loaded.append(key)
        return loaded
    except Exception:
        return []
