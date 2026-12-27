"""Unit tests for wmu.audio."""

from __future__ import annotations

import unittest

from wmu import audio


class TestAudio(unittest.TestCase):
    def test_ps_quote_escapes_single_quotes(self) -> None:
        self.assertEqual(audio.ps_quote("C:\\Mahreen's Sounds\\bell.wav"), "'C:\\Mahreen''s Sounds\\bell.wav'")

    def test_build_ps_play_script_combines_presence_and_playback(self) -> None:
        script = audio.build_ps_play_script(
            r"C:\sounds\agent done.wav",
            volume=100,
            repeat=2,
            repeat_interval=1.5,
            stop_flag_win_path=r"C:\Users\me\stop.flag",
            presence_cfg={"mode": "cursor", "sample_ms": 400, "jitter_px": 3},
        )
        self.assertIn("System.Windows.Forms.Cursor", script)
        self.assertIn("System.Media.SoundPlayer", script)
        self.assertIn("'C:\\sounds\\agent done.wav'", script)
        self.assertIn("$maxRepeat = 2", script)
        self.assertIn("WMU_STATUS:played", script)

    def test_build_ps_play_script_uses_mediaplayer_for_volume_or_mp3(self) -> None:
        script = audio.build_ps_play_script(r"C:\sounds\wake.mp3", volume=65, repeat=1)
        self.assertIn("PresentationCore", script)
        self.assertIn("System.Windows.Media.MediaPlayer", script)
        self.assertIn("$vol = 0.65", script)

    def test_build_ps_play_script_waits_then_checks_mouse(self) -> None:
        script = audio.build_ps_play_script(
            r"C:\sounds\agent_done.wav",
            volume=80,
            presence_cfg={"mode": "cursor", "jitter_px": 3, "sample_ms": 400},
            delay_seconds=10.0,
            agent_turn_win_path=r"C:\Users\me\agent_turn.ts",
            expected_turn_token="1234.500000",
        )
        wait_at = script.index("while ($waited -lt $delayMs)")
        sleep_at = script.index("Start-Sleep -Milliseconds $step")
        mouse_at = script.index("WMU_STATUS:suppressed:cursor_moving:")
        play_at = script.index("WMU_STATUS:played")
        self.assertIn("$delayMs = 10000", script)
        self.assertIn("WMU_STATUS:suppressed:new_prompt", script)
        self.assertLess(wait_at, sleep_at)
        self.assertLess(sleep_at, mouse_at)
        self.assertLess(mouse_at, play_at)
        wait_loop = script[wait_at:script.index("}", sleep_at)]
        self.assertNotIn("cursor_moving", wait_loop)

    def test_parse_ps_output(self) -> None:
        r_sup = audio._parse_ps_output("WMU_STATUS:suppressed:cursor_moving:18.2px\n", 0, "")
        self.assertEqual(r_sup.status, "suppressed")
        self.assertIn("cursor_moving", r_sup.detail)

        r_ok = audio._parse_ps_output("WMU_STATUS:played\n", 0, "")
        self.assertEqual(r_ok.status, "played")

        r_stop = audio._parse_ps_output("WMU_STATUS:stopped\n", 0, "")
        self.assertEqual(r_stop.status, "stopped")

        r_err = audio._parse_ps_output("WMU_STATUS:error:sound_not_found\n", 1, "")
        self.assertEqual(r_err.status, "error")
        self.assertEqual(r_err.detail, "sound_not_found")


if __name__ == "__main__":
    unittest.main()
