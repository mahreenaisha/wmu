"""Unit tests for wmu.cli."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from unittest import mock

from wmu import audio, cli, events


class TestCLI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._env = mock.patch.dict(os.environ, {"WMU_CONFIG_DIR": self._tmp.name}, clear=False)
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_antigravity_hook_tracks_wait_time_and_returns_empty_json(self) -> None:
        # PreInvocation starts the timer
        pre_payload = json.dumps(
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "conversationId": "c1",
                "lastUserInput": "Build feature",
            }
        )
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(pre_payload)), mock.patch("sys.stdout", out), mock.patch.object(
            cli, "spawn_detached"
        ) as spawn:
            rc = cli.main(["hook", "--agent", "antigravity"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "{}")
        spawn.assert_not_called()

        # Simulate elapsed >= 10s by backdating the start timestamp
        state = events._load_state()
        state["agent_starts"]["antigravity:c1"] -= 15.0
        events._save_state(state)

        stop_payload = json.dumps(
            {
                "hookEventName": "Stop",
                "terminationReason": "NO_TOOL_CALL",
                "conversationId": "c1",
                "lastUserInput": "Build feature",
            }
        )
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stop_payload)), mock.patch("sys.stdout", out), mock.patch.object(
            cli, "spawn_detached"
        ) as spawn:
            rc = cli.main(["hook", "--agent", "antigravity"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "{}")
        spawn.assert_called_once()
        self.assertEqual(spawn.call_args.args[0], "agent_done")

    def test_antigravity_hook_schedules_10s_delay_after_reply_by_default(self) -> None:
        events.record_agent_start("antigravity", "c2")
        expected_token = events.get_current_agent_turn_token()
        stop_payload = json.dumps(
            {
                "hookEventName": "Stop",
                "terminationReason": "NO_TOOL_CALL",
                "conversationId": "c2",
            }
        )
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stop_payload)), mock.patch("sys.stdout", out), mock.patch.object(
            cli, "spawn_detached"
        ) as spawn:
            rc = cli.main(["hook", "--agent", "antigravity"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "{}")
        spawn.assert_called_once()
        self.assertEqual(spawn.call_args.kwargs["delay_seconds"], 10.0)
        self.assertEqual(spawn.call_args.kwargs["turn_token"], expected_token)

    def test_antigravity_hook_skips_short_turn_in_wait_threshold_mode(self) -> None:
        cli.main(["config", "--set", "agent_trigger_mode=wait_threshold"])
        events.record_agent_start("antigravity", "c3")
        stop_payload = json.dumps(
            {
                "hookEventName": "Stop",
                "terminationReason": "NO_TOOL_CALL",
                "conversationId": "c3",
            }
        )
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stop_payload)), mock.patch("sys.stdout", out), mock.patch.object(
            cli, "spawn_detached"
        ) as spawn:
            rc = cli.main(["hook", "--agent", "antigravity"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "{}")
        spawn.assert_not_called()

    def test_cursor_shell_approval_waits_then_cancels_if_the_call_finishes(self) -> None:
        start = json.dumps({"hook_event_name": "beforeShellExecution", "command": "git push"})
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(start)), mock.patch("sys.stdout", out), mock.patch.object(
            cli, "spawn_detached"
        ) as spawn:
            rc = cli.main(["hook", "--agent", "cursor"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "{}")
        spawn.assert_called_once()
        self.assertEqual(spawn.call_args.args[0], "agent_attention")
        self.assertEqual(spawn.call_args.kwargs["delay_seconds"], 10.0)
        token = spawn.call_args.kwargs["turn_token"]
        self.assertTrue(token)

        done = json.dumps({"hook_event_name": "afterShellExecution", "command": "git push"})
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(done)), mock.patch("sys.stdout", out), mock.patch.object(
            cli, "spawn_detached"
        ) as spawn:
            rc = cli.main(["hook", "--agent", "cursor"])
        self.assertEqual(rc, 0)
        spawn.assert_not_called()
        self.assertNotEqual(events.get_current_agent_turn_token(), token)

    def test_hook_fails_open_on_malformed_json(self) -> None:
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO("{broken")), mock.patch("sys.stdout", out):
            rc = cli.main(["hook", "--agent", "antigravity"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "{}")

    def test_mute_unmute_and_config_set(self) -> None:
        self.assertEqual(cli.main(["mute"]), 0)
        self.assertEqual(cli.main(["off"]), 0)
        self.assertFalse(cli.load_config()["enabled"])
        self.assertEqual(cli.main(["on"]), 0)
        self.assertTrue(cli.load_config()["enabled"])
        self.assertEqual(cli.main(["unmute"]), 0)
        self.assertEqual(cli.main(["config", "--set", "agent_wait_threshold=12"]), 0)

    def test_terminal_notify_waits_10s_before_mouse_check(self) -> None:
        with mock.patch.object(cli, "spawn_detached") as spawn:
            rc = cli.main(
                [
                    "notify",
                    "--event",
                    "cmd_done",
                    "--duration",
                    "12",
                    "--command",
                    "npm install",
                    "--source",
                    "bash",
                ]
            )
        self.assertEqual(rc, 0)
        spawn.assert_called_once()
        self.assertEqual(spawn.call_args.kwargs["delay_seconds"], 10.0)
        self.assertTrue(spawn.call_args.kwargs["check_presence"])

    def test_setup_choice_defaults_to_detected_targets(self) -> None:
        cursor = mock.Mock(name="cursor-status")
        cursor.name = "cursor"
        cursor.detected = True
        cursor.installed = False
        bash = mock.Mock(name="bash-status")
        bash.name = "bash"
        bash.detected = True
        bash.installed = False
        zsh = mock.Mock(name="zsh-status")
        zsh.name = "zsh"
        zsh.detected = False
        zsh.installed = False
        rows = [("agent", cursor), ("shell", bash), ("shell", zsh)]

        self.assertEqual(cli._parse_setup_choice("", rows), (["cursor"], ["bash"]))
        cursor.installed = True
        bash.installed = True
        self.assertEqual(cli._parse_setup_choice("", rows), ([], []))
        cursor.installed = False
        bash.installed = False
        self.assertEqual(cli._parse_setup_choice("3", rows), ([], ["zsh"]))
        self.assertEqual(cli._parse_setup_choice("all", rows), (["cursor"], ["bash", "zsh"]))
        self.assertIsNone(cli._parse_setup_choice("q", rows))
        with self.assertRaises(ValueError):
            cli._parse_setup_choice("9", rows)

    def test_chime_sets_one_activity(self) -> None:
        with mock.patch("sys.stdin.isatty", return_value=True), mock.patch(
            "builtins.input", side_effect=["1", "2", "", "q"]
        ), mock.patch.object(cli, "play_sync"):
            rc = cli.main(["chime"])
        self.assertEqual(rc, 0)
        cfg = cli.load_config()
        self.assertEqual(cfg["events"]["agent_done"]["sound"], "builtin:agent_attention.wav")
        self.assertEqual(cfg["events"]["cmd_done"]["sound"], "builtin:cmd_done.wav")

    def test_chime_apply_to_all_uses_the_heard_sound(self) -> None:
        with mock.patch("sys.stdin.isatty", return_value=True), mock.patch(
            "builtins.input", side_effect=["3", "2", "all", "q"]
        ), mock.patch.object(cli, "play_sync"):
            rc = cli.main(["chime"])
        self.assertEqual(rc, 0)
        cfg = cli.load_config()
        for event in ("agent_done", "agent_attention", "cmd_done", "cmd_failed"):
            self.assertEqual(cfg["events"][event]["sound"], "builtin:agent_attention.wav")

    def test_chime_without_a_tty_does_not_prompt(self) -> None:
        out = io.StringIO()
        with mock.patch("sys.stdin.isatty", return_value=False), mock.patch("sys.stdout", out), mock.patch(
            "builtins.input", side_effect=AssertionError("should not prompt")
        ):
            rc = cli.main(["chime"])
        self.assertEqual(rc, 0)
        self.assertIn("Needs you", out.getvalue())

    def test_manual_test_plays_immediately(self) -> None:
        with mock.patch.object(cli, "play_sync", return_value=audio.PlayResult("played", "test", "")) as play:
            rc = cli.main(["test", "agent_done", "--ignore-presence"])
        self.assertEqual(rc, 0)
        self.assertEqual(play.call_args.kwargs["delay_seconds"], 0.0)

    def test_wmu_run_preserves_exit_code_and_sets_wmu_active(self) -> None:
        with mock.patch.object(cli, "spawn_detached") as spawn:
            rc = cli.main(["run", "--", "python3", "-c", "import os, sys; assert os.environ.get('WMU_ACTIVE') == '1'; sys.exit(0)"])
        self.assertEqual(rc, 0)
        spawn.assert_called_once()
        self.assertEqual(spawn.call_args.args[0], "cmd_done")
        self.assertEqual(spawn.call_args.kwargs["delay_seconds"], 10.0)


if __name__ == "__main__":
    unittest.main()
