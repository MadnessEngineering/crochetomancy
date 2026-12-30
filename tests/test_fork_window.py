"""Fork hook: Shellomancy tab first, Warp window fallback.

Run from the hooks dir: python3 -m unittest discover -s tests -p "test_fork_window.py" -v
Uses the real shellomancy_client against a fake app (Unix-socket broker +
loopback HTTP), so the request the hook sends is checked end to end.
"""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HOOKS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOOKS_DIR))

from utils import fork_window  # noqa: E402

CLIENT_DIR = fork_window.SHELLOMANCY_CLIENT_DIR
FAKE_APP = CLIENT_DIR / "test_shellomancy_client.py"


def _load_fake_app():
    sys.path.insert(0, str(CLIENT_DIR))
    spec = importlib.util.spec_from_file_location("shellomancy_client_tests", FAKE_APP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.FakeApp


@unittest.skipUnless(FAKE_APP.is_file(), "shellomancy checkout not found")
class ForkInShellomancyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="smf")
        self.dir = Path(self.tmp.name)
        self.env = mock.patch.dict(
            os.environ, {"WARP_LOCAL_CONTROL_DISCOVERY_DIR": str(self.dir)}
        )
        self.env.start()
        self.claude_dir = mock.patch.object(fork_window, "CLAUDE_DIR", self.dir)
        self.claude_dir.start()
        self.app = _load_fake_app()(self.dir)

    def tearDown(self):
        self.app.close()
        self.claude_dir.stop()
        self.env.stop()
        self.tmp.cleanup()

    def _no_key_window(self, windows):
        """Untargeted tab.create is refused, as the app does with no key window."""

        def reply(envelope):
            kind = envelope["action"]["kind"]
            if kind == "window.list":
                return {"status": "ok", "data": {"windows": windows}}
            if kind == "tab.create" and "window" not in envelope["target"]:
                return {
                    "status": "error",
                    "error": {"code": "ambiguous_target", "message": "no active window"},
                }
            return {"status": "ok", "data": {"created": True}}

        self.app.reply = reply

    def _kinds(self):
        return [envelope["action"]["kind"] for _, _, envelope in self.app.http_requests]

    def test_opens_tab_running_claude_attach(self):
        self.app.write_record()
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "/Users/x/.emclau"}):
            opened = fork_window.open_fork_in_shellomancy("1f8b2155", "/tmp", "anathesmelt", "purple")

        self.assertTrue(opened)
        params = self.app.http_requests[0][2]["action"]["params"]
        self.assertEqual(params["title"], "⑂ anathesmelt 1f8b2155")
        self.assertEqual(params["color"], "magenta")
        self.assertEqual(params["cwd"], "/tmp")
        self.assertTrue(params["command"].startswith("CLAUDE_CONFIG_DIR=/Users/x/.emclau "))
        self.assertTrue(params["command"].endswith(" attach 1f8b2155"))
        self.assertNotIn("\n", params["command"])

    def test_returns_false_without_a_running_instance(self):
        self.assertFalse(
            fork_window.open_fork_in_shellomancy("1f8b2155", "/tmp", "anathesmelt", "blue")
        )
        self.assertEqual(self.app.http_requests, [])

    def test_returns_false_when_the_app_refuses(self):
        self.app.reply = lambda envelope: {
            "status": "error",
            "error": {"code": "insufficient_permissions", "message": "no commands"},
        }
        self.app.write_record()
        self.assertFalse(
            fork_window.open_fork_in_shellomancy("1f8b2155", "/tmp", "anathesmelt", "blue")
        )
        self.assertEqual(self._kinds(), ["tab.create"])
        log = (self.dir / fork_window.LOG_NAME).read_text()
        self.assertIn("1f8b2155", log)
        self.assertIn("insufficient_permissions", log)

    def test_without_a_key_window_parks_the_tab_in_quake_unfocused(self):
        self._no_key_window([
            {"window_id": "1", "is_quake": False},
            {"window_id": "0", "is_quake": True},
        ])
        self.app.write_record()
        self.assertTrue(
            fork_window.open_fork_in_shellomancy("1f8b2155", "/tmp", "anathesmelt", "blue")
        )
        self.assertEqual(self._kinds(), ["tab.create", "window.list", "tab.create"])
        retry = self.app.http_requests[2][2]
        self.assertEqual(retry["target"], {"window": {"type": "id", "id": "0"}})
        self.assertIs(retry["action"]["params"]["focus"], False)
        self.assertEqual(retry["action"]["params"]["title"], "⑂ anathesmelt 1f8b2155")

    def test_without_a_key_window_or_quake_uses_the_first_window(self):
        self._no_key_window([{"window_id": "3", "is_quake": False}, {"window_id": "4"}])
        self.app.write_record()
        self.assertTrue(
            fork_window.open_fork_in_shellomancy("1f8b2155", "/tmp", "anathesmelt", "blue")
        )
        self.assertEqual(self.app.http_requests[2][2]["target"], {"window": {"type": "id", "id": "3"}})

    def test_without_any_window_declines(self):
        self._no_key_window([])
        self.app.write_record()
        self.assertFalse(
            fork_window.open_fork_in_shellomancy("1f8b2155", "/tmp", "anathesmelt", "blue")
        )
        self.assertIn("ambiguous_target", (self.dir / fork_window.LOG_NAME).read_text())


class OpenForkWindowTest(unittest.TestCase):
    def setUp(self):
        # detect_project shells out to git; keep subprocess mocks to the hook's own calls.
        patcher = mock.patch.object(fork_window, "detect_project", return_value="anathesmelt")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _input(self, session_id="1f8b2155-aaaa-bbbb-cccc-000000000000"):
        return {"source": "fork", "session_id": session_id, "cwd": "/tmp"}

    def test_prefers_shellomancy_and_skips_warp(self):
        with mock.patch.object(fork_window.sys, "platform", "darwin"), \
             mock.patch.object(Path, "is_dir", return_value=True), \
             mock.patch.object(fork_window, "open_fork_in_shellomancy", return_value=True) as tab, \
             mock.patch.object(fork_window, "_write_launch_config") as warp:
            self.assertEqual(fork_window.open_fork_window(self._input()), "shellomancy")
        tab.assert_called_once()
        warp.assert_not_called()

    def test_falls_back_to_warp_when_shellomancy_declines(self):
        with mock.patch.object(fork_window.sys, "platform", "darwin"), \
             mock.patch.object(Path, "is_dir", return_value=True), \
             mock.patch.object(fork_window, "open_fork_in_shellomancy", return_value=False), \
             mock.patch.object(fork_window, "warp_installed", return_value=True), \
             mock.patch.object(fork_window, "_prune_old_configs"), \
             mock.patch.object(Path, "mkdir"), \
             mock.patch.object(fork_window, "_write_launch_config", return_value=Path("/x/claude-fork-1f8b2155.yaml")) as warp, \
             mock.patch.object(fork_window.subprocess, "Popen") as popen:
            result = fork_window.open_fork_window(self._input())
        self.assertEqual(result, Path("/x/claude-fork-1f8b2155.yaml"))
        warp.assert_called_once()
        popen.assert_called_once()

    def test_use_shellomancy_false_goes_straight_to_warp(self):
        with mock.patch.object(fork_window.sys, "platform", "darwin"), \
             mock.patch.object(Path, "is_dir", return_value=True), \
             mock.patch.object(fork_window, "open_fork_in_shellomancy") as tab, \
             mock.patch.object(fork_window, "warp_installed", return_value=False):
            self.assertIsNone(fork_window.open_fork_window(self._input(), use_shellomancy=False))
        tab.assert_not_called()

    def test_rejects_non_hex_session_ids(self):
        with mock.patch.object(fork_window.sys, "platform", "darwin"), \
             mock.patch.object(Path, "is_dir", return_value=True), \
             mock.patch.object(fork_window, "open_fork_in_shellomancy") as tab:
            for bad in ["1f8b215;", "$(rm -r)", "ABC"]:
                self.assertIsNone(fork_window.open_fork_window(self._input(bad + "-rest")))
        tab.assert_not_called()


class ForkVsBackgroundTest(unittest.TestCase):
    """A backgrounded session also arrives as source "fork"; state.json splits them."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fkb")
        self.claude_dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        for target, value in [
            ("CLAUDE_DIR", self.claude_dir),
            ("detect_project", lambda cwd: "anathesmelt"),
        ]:
            patcher = mock.patch.object(fork_window, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(fork_window.sys, "platform", "darwin")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _job(self, state):
        job = self.claude_dir / "jobs" / "1f8b2155"
        job.mkdir(parents=True)
        if state is not None:
            (job / "state.json").write_text(json.dumps(state))

    def _open(self, **flags):
        data = {"source": "fork", "session_id": "1f8b2155-aaaa-bbbb-cccc-000000000000", "cwd": "/tmp"}
        with mock.patch.object(fork_window, "open_fork_in_shellomancy", return_value=True) as tab:
            result = fork_window.open_fork_window(data, **flags)
        return result, tab

    def test_real_fork_opens_with_fork_glyph(self):
        self._job({"forkParentSessionId": "67d0f23a-0000", "template": "bg"})
        result, tab = self._open(on_background=False)
        self.assertEqual(result, "shellomancy")
        self.assertEqual(tab.call_args.args[-1], "fork")

    def test_real_fork_skipped_when_on_fork_off(self):
        self._job({"forkParentSessionId": "67d0f23a-0000"})
        result, tab = self._open(on_fork=False)
        self.assertIsNone(result)
        tab.assert_not_called()

    def test_background_move_opens_as_background(self):
        self._job({"template": "bg", "sessionId": "1f8b2155-aaaa", "resumeSessionId": "1f8b2155-aaaa"})
        result, tab = self._open(on_fork=False)
        self.assertEqual(result, "shellomancy")
        self.assertEqual(tab.call_args.args[-1], "background")

    def test_background_move_skipped_when_on_background_off(self):
        self._job({"template": "bg"})
        result, tab = self._open(on_background=False)
        self.assertIsNone(result)
        tab.assert_not_called()

    def test_missing_state_counts_as_fork(self):
        self._job(None)
        self.assertEqual(fork_window.job_kind("1f8b2155"), "fork")
        result, _ = self._open(on_background=False)
        self.assertEqual(result, "shellomancy")

    def test_titles(self):
        self.assertEqual(fork_window._tab_title("p", "1f8b2155", "fork"), "⑂ p 1f8b2155")
        self.assertEqual(fork_window._tab_title("p", "1f8b2155", "background"), "⇣ p 1f8b2155")


if __name__ == "__main__":
    unittest.main()
