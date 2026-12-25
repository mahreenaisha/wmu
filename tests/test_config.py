"""Unit tests for wmu.config."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from wmu import config


class TestConfig(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._env = mock.patch.dict(os.environ, {"WMU_CONFIG_DIR": self._tmp.name}, clear=False)
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_defaults_include_10s_thresholds_and_cursor_mode(self) -> None:
        cfg = config.load_config()
        self.assertEqual(cfg["agent_trigger_mode"], "delay_after_reply")
        self.assertEqual(cfg["agent_after_reply_delay"], 10.0)
        self.assertEqual(cfg["agent_wait_threshold"], 10.0)
        self.assertEqual(cfg["cmd_threshold"], 10.0)
        self.assertEqual(cfg["presence"]["mode"], "cursor")
        self.assertEqual(cfg["presence"]["jitter_px"], 3)

    def test_save_and_deep_merge(self) -> None:
        cfg = config.load_config()
        cfg["volume"] = 42
        config.save_config(cfg)

        # Write a partial config to ensure defaults are preserved
        config.atomic_write_json(config.get_config_path(), {"volume": 55, "presence": {"jitter_px": 5}})
        loaded = config.load_config()
        self.assertEqual(loaded["volume"], 55)
        self.assertEqual(loaded["presence"]["jitter_px"], 5)
        self.assertEqual(loaded["presence"]["mode"], "cursor")

    def test_corrupt_config_falls_back_to_defaults(self) -> None:
        path = config.get_config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not valid json", encoding="utf-8")
        loaded = config.load_config()
        self.assertTrue(loaded["enabled"])
        self.assertEqual(loaded["cmd_threshold"], 10.0)

    def test_resolve_builtin_sounds_exist(self) -> None:
        cfg = config.load_config()
        for event in config.VALID_EVENTS:
            resolved, warn = config.resolve_sound_path(event, cfg)
            self.assertIsNone(warn)
            self.assertTrue(resolved.is_file(), f"Missing bundled sound: {resolved}")

    def test_missing_custom_sound_falls_back_with_warning(self) -> None:
        cfg = config.load_config()
        cfg["events"]["agent_done"]["sound"] = str(Path(self._tmp.name) / "does_not_exist.wav")
        resolved, warn = config.resolve_sound_path("agent_done", cfg)
        self.assertIsNotNone(warn)
        self.assertTrue(resolved.is_file())
        self.assertEqual(resolved.name, "agent_done.wav")

    def test_set_nested_value_coercion(self) -> None:
        cfg = config.load_config()
        self.assertIs(config.set_nested_value(cfg, "enabled", "false"), False)
        self.assertEqual(config.set_nested_value(cfg, "agent_wait_threshold", "20"), 20)
        self.assertEqual(config.set_nested_value(cfg, "presence.mode", "input"), "input")


if __name__ == "__main__":
    unittest.main()
