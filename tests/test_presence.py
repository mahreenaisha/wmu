"""Unit tests for wmu.presence."""

from __future__ import annotations

import unittest
from unittest import mock

from wmu import presence


class TestPresence(unittest.TestCase):
    def test_jitter_tolerance(self) -> None:
        self.assertFalse(presence.is_cursor_moved((100, 100), (102, 101), jitter_px=3))
        self.assertFalse(presence.is_cursor_moved((100, 100), (103, 100), jitter_px=3))
        self.assertTrue(presence.is_cursor_moved((100, 100), (104, 100), jitter_px=3))
        self.assertTrue(presence.is_cursor_moved((100, 100), (103, 103), jitter_px=3))

    def test_always_mode_disables_presence_check(self) -> None:
        res = presence.check_user_awake({"presence": {"mode": "always"}})
        self.assertFalse(res.awake)
        self.assertEqual(res.status, "disabled")
        self.assertEqual(presence.build_ps_presence_snippet({"mode": "always"}), "")

    def test_build_ps_presence_snippet_modes(self) -> None:
        cursor_ps = presence.build_ps_presence_snippet({"mode": "cursor", "sample_ms": 300, "jitter_px": 4, "idle_seconds": 10})
        self.assertIn("System.Windows.Forms.Cursor", cursor_ps)
        self.assertIn("Start-Sleep -Milliseconds 300", cursor_ps)
        self.assertIn("WMU_STATUS:suppressed:cursor_moving:", cursor_ps)
        self.assertIn("GetLastInputInfo", cursor_ps)
        self.assertLess(cursor_ps.index("GetLastInputInfo"), cursor_ps.index("System.Windows.Forms.Cursor"))

        input_ps = presence.build_ps_presence_snippet({"mode": "input", "idle_seconds": 12})
        self.assertIn("GetLastInputInfo", input_ps)
        self.assertIn("WMU_STATUS:suppressed:input_active", input_ps)

    def test_fail_open_on_backend_error(self) -> None:
        with mock.patch.object(presence, "is_windows", return_value=False), mock.patch.object(
            presence, "is_wsl", return_value=True
        ), mock.patch.object(presence, "_check_presence_wsl", side_effect=RuntimeError("boom")):
            res = presence.check_user_awake({"presence": {"mode": "cursor"}})
        self.assertFalse(res.awake)
        self.assertEqual(res.status, "fail_open")


if __name__ == "__main__":
    unittest.main()
