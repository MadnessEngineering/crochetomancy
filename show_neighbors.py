#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = [
#     "pymongo",
#     "python-dotenv",
# ]
# ///
"""What each live Claude session will be told about the others on its next prompt.

Read-only: it changes no presence record and no session's memory of what it
was already shown. The switches are set with madctl, for example
`madctl flags set neighbors_window_minutes 60` (see `madctl flags show neighbors_max`).

  uv run --script ~/.claude/hooks/show_neighbors.py          live sessions and their next block
  uv run --script ~/.claude/hooks/show_neighbors.py --full   the whole block, ignoring what each was already shown
  uv run --script ~/.claude/hooks/show_neighbors.py f2f6     only sessions whose id starts with f2f6
"""

import argparse
import re
import sys
from datetime import timedelta
from pathlib import Path

from utils.hook_env import load_hook_env
load_hook_env()  # same CLAUDE_MONGO_URI the hooks use

from utils.flags import cfg as _cfg, layers, registry, resolve  # noqa: E402
from utils import neighbors as nb  # noqa: E402
from utils.injected_todos import load_shown  # noqa: E402

SWITCHES = ("session_neighbors", "mongo_logging", "neighbors_window_minutes",
            "neighbors_max", "neighbors_prompt_chars")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("session", nargs="?", help="only sessions whose id starts with this")
    parser.add_argument("--full", action="store_true",
                        help="show the whole block, as on a session's first prompt")
    args = parser.parse_args(argv)

    reg, lay = registry(), layers()
    print("Switches (madctl flags):")
    for key in SWITCHES:
        value, source = resolve(reg, lay, key)
        print(f"  {key:<26} {str(value):<6} {source}")
    s = nb.settings()
    if not (_cfg('session_neighbors') and _cfg('mongo_logging')):
        print("\nOff: nothing is recorded or injected unless session_neighbors and mongo_logging are both on."
              " What is already stored is shown below.")

    try:
        client = nb._client()
        client.admin.command("ping")
    except Exception as e:  # noqa: BLE001
        print(f"\nCan't reach mongod at {nb._uri()} ({e.__class__.__name__}).")
        return 1
    try:
        now = nb._now()
        coll = nb._sessions(client)
        query = {"last_seen": {"$gte": now - timedelta(minutes=s["window"])}}
        if args.session:
            query["_id"] = {"$regex": "^" + re.escape(args.session)}
        live = list(coll.find(query).sort("last_seen", -1))
        print(f"\n{coll.count_documents({})} session(s) stored in {nb.DB_NAME}; "
              f"{len(live)} live in the last {s['window']} min"
              + (f" matching {args.session!r}" if args.session else "") + ".")
        for doc in live:
            sid = str(doc["_id"])
            docs, repos = nb.find_neighbors(client, sid, doc.get("cwd") or "", now, s["window"], s["max"])
            shown = {} if args.full else load_shown(sid, nb.MEMORY_KEY)
            text, _ = nb.format_block(docs, repos, now, shown, s["window"], s["prompt_chars"])
            where = Path(doc.get("cwd") or "?").name
            repo_names = ", ".join(Path(r).name for r in repos) or "none"
            print(f"\n{sid[:8]} · {nb._ago(doc['last_seen'], now)} · in {where} · repos: {repo_names}")
            if text:
                print("\n".join("    " + line for line in text.splitlines()))
            elif docs:
                print("    (next prompt gets nothing new: it was already shown these sessions; --full shows them)")
            else:
                print("    (next prompt gets nothing: no other live session shares these repos)")
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
