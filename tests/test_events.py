"""Unit tests for wmu.events."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from unittest import mock

from wmu import config, events


class TestEvents(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._env = mock.patch.dict(os.environ, {"WMU_CONFIG_DIR": self._tmp.name}, clear=False)
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_agent_wait_time_tracking_and_expiry(self) -> None:
        events.record_agent_start("antigravity", "conv-1", timestamp=1000.0)
        elapsed = events.consume_agent_elapsed("antigravity", "conv-1", timestamp=1014.5)
        self.assertEqual(elapsed, 14.5)
        # Consumed entry is cleared
        self.assertIsNone(events.consume_agent_elapsed("antigravity", "conv-1", timestamp=1020.0))

        # Stale entry expires cleanly
        events.record_agent_start("antigravity", "conv-old", timestamp=1000.0)
        self.assertIsNone(events.consume_agent_elapsed("antigravity", "conv-old", timestamp=1000.0 + 9000.0))

    def test_quiet_hours_wraparound(self) -> None:
        cfg = config.load_config()
        cfg["quiet_hours"] = {"enabled": True, "start": "23:00", "end": "07:00"}
        self.assertTrue(events.is_quiet_hours(cfg, dt.datetime(2026, 1, 1, 23, 30)))
        self.assertTrue(events.is_quiet_hours(cfg, dt.datetime(2026, 1, 2, 2, 15)))
        self.assertFalse(events.is_quiet_hours(cfg, dt.datetime(2026, 1, 2, 12, 0)))

    def test_extract_base_command_and_ignore_list(self) -> None:
        cfg = config.load_config()
        self.assertEqual(events.extract_base_command("FOO=1 sudo /usr/bin/vim notes.txt"), "vim")
        self.assertEqual(events.extract_base_command("C:\\tools\\python.exe script.py"), "python")
        self.assertTrue(events.is_ignored_command("sudo nvim main.py", cfg))
        self.assertFalse(events.is_ignored_command("npm install", cfg))
        self.assertTrue(events.is_ignored_command("python3", cfg))
        self.assertFalse(events.is_ignored_command("python3 scripts/setup.py", cfg))
        script = events.evaluate_event("cmd_done", cfg, duration=15.0, command="python3 scripts/setup.py")
        self.assertTrue(script.should_notify)
        short = events.evaluate_event("cmd_done", cfg, duration=1.0, command="python3 scripts/setup.py")
        self.assertTrue(short.should_notify)
        repl = events.evaluate_event("agent_attention", cfg, duration=12.0, command="vim notes.txt")
        self.assertFalse(repl.should_notify)
        self.assertEqual(repl.reason, "ignored_command")

    def test_install_only_filter_mode(self) -> None:
        cfg = config.load_config()
        cfg["cmd_filter_mode"] = "install_only"
        self.assertTrue(events.matches_install_pattern("sudo apt-get install -y ffmpeg", cfg))
        self.assertTrue(events.matches_install_pattern("pip install requests", cfg))
        self.assertFalse(events.matches_install_pattern("pytest -q", cfg))

        d_skip = events.evaluate_event("cmd_done", cfg, duration=25.0, command="pytest -q")
        self.assertFalse(d_skip.should_notify)
        self.assertEqual(d_skip.reason, "not_install_command")

        d_ok = events.evaluate_event("cmd_done", cfg, duration=25.0, command="npm install lodash")
        self.assertTrue(d_ok.should_notify)

    def test_thresholds_and_cooldown(self) -> None:
        cfg = config.load_config()
        cfg["agent_trigger_mode"] = "wait_threshold"
        short_agent = events.evaluate_event("agent_done", cfg, duration=4.2, now_ts=100.0)
        self.assertFalse(short_agent.should_notify)
        self.assertEqual(short_agent.reason, "below_threshold")

        ok_agent = events.evaluate_event("agent_done", cfg, duration=12.0, now_ts=100.0)
        self.assertTrue(ok_agent.should_notify)
        events.mark_notified("agent_done", now=100.0)

        cool = events.evaluate_event("agent_done", cfg, duration=15.0, now_ts=101.5)
        self.assertFalse(cool.should_notify)
        self.assertEqual(cool.reason, "cooldown")

        after = events.evaluate_event("agent_done", cfg, duration=15.0, now_ts=105.0)
        self.assertTrue(after.should_notify)

    def test_delay_after_reply_allows_short_turns(self) -> None:
        cfg = config.load_config()
        cfg["agent_trigger_mode"] = "delay_after_reply"
        decision = events.evaluate_event("agent_done", cfg, duration=1.5, now_ts=200.0)
        self.assertTrue(decision.should_notify)

    def test_wmu_active_suppresses_shell_hook_double_beep(self) -> None:
        cfg = config.load_config()
        with mock.patch.dict(os.environ, {"WMU_ACTIVE": "1"}, clear=False):
            decision = events.evaluate_event("cmd_done", cfg, duration=20.0, command="npm install", from_shell_hook=True)
            self.assertFalse(decision.should_notify)
            self.assertEqual(decision.reason, "wrapped_by_wmu_run")

    def test_history_ring_buffer_bounded(self) -> None:
        for i in range(60):
            events.append_history(event="agent_done", status="played", label=f"item-{i}")
        items = events.load_history(limit=60)
        self.assertEqual(len(items), events.MAX_HISTORY_ENTRIES)
        self.assertEqual(items[0]["label"], "item-59")


if __name__ == "__main__":
    unittest.main()
