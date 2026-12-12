"""When a hook may set the Claude Code session title (`sessionTitle`).

The hooks name sessions by full UUID so a chat is greppable across Claude
Code, MQTT and Mongo. Emitting that title on every SessionStart clobbered
titles set elsewhere: resuming a Claude mobile app thread flipped "tasker 2"
back to the UUID, and the UUID hid Claude's own ai-title in the thread list.

`session_title` in hooks_config.json picks the policy:

  "off"     never set a title (false works too)
  "once"    only while the session has no title yet; never replaces one the
            user, the app or Claude set. The bare UUID we set may still gain
            its agent-name slug. Default.
  "always"  every SessionStart / named prompt, the old behavior (true works too)

Only the visible title is gated; MQTT and Mongo still get `session_title`.
"""

import json

MODES = ("off", "once", "always")
DEFAULT_MODE = "once"


def title_mode(value) -> str:
    if value is False or value in ("off", "never", "none", "false"):
        return "off"
    if value is True or value in ("always", "on", "true"):
        return "always"
    return value if value in MODES else DEFAULT_MODE


def current_titles(transcript_path) -> tuple[str | None, str | None]:
    """Latest (custom-title, ai-title) recorded in the transcript, if any.

    Claude Code re-stamps both every turn, so the last entry is the live one.
    A missing or unreadable transcript (fresh session) reads as untitled.
    """
    custom = ai = None
    if not transcript_path:
        return custom, ai
    try:
        with open(transcript_path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"custom-title"' not in line and '"ai-title"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if entry.get("type") == "custom-title" and entry.get("customTitle"):
                    custom = entry["customTitle"]
                elif entry.get("type") == "ai-title" and entry.get("aiTitle"):
                    ai = entry["aiTitle"]
    except OSError:
        pass
    return custom, ai


def may_set_title(mode, transcript_path, session_id, new_title) -> bool:
    """Whether emitting `new_title` respects the configured policy."""
    mode = title_mode(mode)
    if mode == "off":
        return False
    if mode == "always":
        return True
    custom, ai = current_titles(transcript_path)
    if custom is None:
        return ai is None
    # Our own bare-UUID title may be upgraded to "UUID · slug"; anything else
    # (a rename from the app or /rename) stays put.
    return custom == session_id and new_title != custom
