"""Unit tests for wmu.integrations (agents, shells, and safe file helpers)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from wmu import cli
from wmu.integrations import agents, common, shells


class TestIntegrations(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self._env = mock.patch.dict(
            os.environ,
            {"WMU_TEST_HOME": str(self.home), "WMU_CONFIG_DIR": str(self.home / ".config" / "wmu")},
            clear=False,
        )
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_marked_block_upsert_idempotent_and_remove(self) -> None:
        target = self.home / ".bashrc"
        target.write_text("export FOO=bar\n", encoding="utf-8")

        backup = common.upsert_marked_block(target, "echo first")
        self.assertIsNotNone(backup)
        self.assertTrue(backup.is_file())
        self.assertTrue(common.has_marked_block(target))

        common.upsert_marked_block(target, "echo second")
        content = target.read_text(encoding="utf-8")
        self.assertEqual(content.count(common.START_MARKER), 1)
        self.assertIn("echo second", content)
        self.assertIn("export FOO=bar", content)

        self.assertTrue(common.remove_marked_block(target))
        self.assertFalse(common.has_marked_block(target))
        self.assertIn("export FOO=bar", target.read_text(encoding="utf-8"))

    def test_antigravity_workspace_install_preserves_existing_hooks(self) -> None:
        ws = self.home / "project"
        hooks_path = ws / ".agents" / "hooks.json"
        hooks_path.parent.mkdir(parents=True, exist_ok=True)
        hooks_path.write_text(
            json.dumps({"lint-checker": {"PostToolUse": []}}, indent=2),
            encoding="utf-8",
        )

        res = agents.install_agent("antigravity", workspace=ws)
        self.assertTrue(res.ok)
        self.assertEqual(res.action, "installed")
        self.assertTrue((hooks_path.with_name("hooks.json.wmu.bak")).is_file())

        data = json.loads(hooks_path.read_text(encoding="utf-8"))
        self.assertIn("lint-checker", data)
        self.assertIn("wmu-notifier", data)
        self.assertIn("PreInvocation", data["wmu-notifier"])
        self.assertIn("Stop", data["wmu-notifier"])

        # Re-install is idempotent
        agents.install_agent("antigravity", workspace=ws)
        data2 = json.loads(hooks_path.read_text(encoding="utf-8"))
        self.assertEqual(len(data2["wmu-notifier"]["Stop"]), 1)

        # Uninstall preserves unrelated hooks
        un = agents.uninstall_agent("antigravity", workspace=ws)
        self.assertEqual(un.action, "uninstalled")
        data3 = json.loads(hooks_path.read_text(encoding="utf-8"))
        self.assertIn("lint-checker", data3)
        self.assertNotIn("wmu-notifier", data3)

    def test_claude_cursor_gemini_merge_and_uninstall(self) -> None:
        # Claude Code with existing hook
        claude_cfg = self.home / ".claude" / "settings.json"
        claude_cfg.parent.mkdir(parents=True, exist_ok=True)
        claude_cfg.write_text(
            json.dumps({"hooks": {"Stop": [{"matcher": "", "hooks": [{"type": "command", "command": "echo user"}]}]}}),
            encoding="utf-8",
        )
        agents.install_agent("claude_code")
        agents.install_agent("claude_code")  # idempotent
        c_data = json.loads(claude_cfg.read_text(encoding="utf-8"))
        self.assertEqual(len(c_data["hooks"]["Stop"]), 2)
        agents.uninstall_agent("claude_code")
        c_after = json.loads(claude_cfg.read_text(encoding="utf-8"))
        self.assertEqual(len(c_after["hooks"]["Stop"]), 1)
        self.assertEqual(c_after["hooks"]["Stop"][0]["hooks"][0]["command"], "echo user")

        # Cursor
        agents.install_agent("cursor")
        cur_data = json.loads((self.home / ".cursor" / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("beforeSubmitPrompt", cur_data["hooks"])
        self.assertIn("stop", cur_data["hooks"])
        self.assertIn("beforeShellExecution", cur_data["hooks"])
        self.assertIn("afterShellExecution", cur_data["hooks"])
        self.assertIn("beforeMCPExecution", cur_data["hooks"])
        self.assertIn("afterMCPExecution", cur_data["hooks"])
        agents.uninstall_agent("cursor")
        cur_after = json.loads((self.home / ".cursor" / "hooks.json").read_text(encoding="utf-8"))
        self.assertNotIn("hooks", cur_after)

        # Gemini CLI
        agents.install_agent("gemini_cli")
        gem_data = json.loads((self.home / ".gemini" / "settings.json").read_text(encoding="utf-8"))
        self.assertIn("BeforeAgent", gem_data["hooks"])
        self.assertIn("AfterAgent", gem_data["hooks"])
        agents.uninstall_agent("gemini_cli")
        gem_after = json.loads((self.home / ".gemini" / "settings.json").read_text(encoding="utf-8"))
        self.assertNotIn("hooks", gem_after)

    def test_codex_install_preserves_existing_notify_and_places_before_tables(self) -> None:
        codex_cfg = self.home / ".codex" / "config.toml"
        codex_cfg.parent.mkdir(parents=True, exist_ok=True)
        codex_cfg.write_text("[model]\nname = 'o3'\n", encoding="utf-8")

        res = agents.install_agent("codex")
        self.assertTrue(res.ok)
        text = codex_cfg.read_text(encoding="utf-8")
        self.assertLess(text.index("notify ="), text.index("[model]"))

        agents.uninstall_agent("codex")
        self.assertNotIn("wmu hook --agent codex", codex_cfg.read_text(encoding="utf-8"))

        # Existing user notify must NOT be overwritten
        codex_cfg.write_text('notify = ["echo", "mine"]\n', encoding="utf-8")
        skip = agents.install_agent("codex")
        self.assertFalse(skip.ok)
        self.assertEqual(skip.action, "skipped")
        self.assertIn('notify = ["echo", "mine"]', codex_cfg.read_text(encoding="utf-8"))

    def test_bash_hook_chimes_when_a_command_waits_for_input(self) -> None:
        block = shells._bash_block("wmu")
        self.assertIn("agent_attention", block)
        self.assertIn("/proc/$pid/syscall", block)
        self.assertIn("cmd_done", block)

    def test_shell_install_and_uninstall(self) -> None:
        for name in ("bash", "zsh", "powershell", "clink"):
            res = shells.install_shell(name)
            self.assertTrue(res.ok, f"failed to install {name}")
            self.assertEqual(res.action, "installed")
            self.assertIsNotNone(res.path)
            self.assertTrue(res.path.is_file())

            un = shells.uninstall_shell(name)
            self.assertTrue(un.ok)
            self.assertEqual(un.action, "uninstalled")

    def test_cli_setup_list_and_workspace_install(self) -> None:
        ws = self.home / "ws"
        ws.mkdir()
        self.assertEqual(cli.main(["setup", "--list"]), 0)
        self.assertEqual(cli.main(["setup", "--agent", "antigravity", "--workspace", str(ws)]), 0)
        self.assertTrue((ws / ".agents" / "hooks.json").is_file())
        self.assertEqual(cli.main(["uninstall", "--agent", "antigravity", "--workspace", str(ws)]), 0)

    def test_antigravity_multi_home_install_and_uninstall(self) -> None:
        wsl_home = self.home / "wsl_home"
        win_home = self.home / "mnt_c_home"
        (wsl_home / ".gemini" / "config").mkdir(parents=True)
        (win_home / ".gemini" / "config").mkdir(parents=True)

        with mock.patch.dict(os.environ, {"WMU_TEST_HOME": ""}, clear=False), mock.patch.object(
            agents, "_candidate_homes", return_value=[wsl_home, win_home]
        ):
            res = agents.install_agent("antigravity")
            self.assertTrue(res.ok)
            wsl_hooks = wsl_home / ".gemini" / "config" / "hooks.json"
            win_hooks = win_home / ".gemini" / "config" / "hooks.json"
            self.assertTrue(wsl_hooks.is_file())
            self.assertTrue(win_hooks.is_file())
            self.assertIn("wmu-notifier", json.loads(wsl_hooks.read_text(encoding="utf-8")))
            self.assertIn("wmu-notifier", json.loads(win_hooks.read_text(encoding="utf-8")))

            st = next(s for s in agents.get_agent_statuses() if s.name == "antigravity")
            self.assertTrue(st.installed)
            self.assertIn("2/2 configs", st.note)

            un = agents.uninstall_agent("antigravity")
            self.assertEqual(un.action, "uninstalled")
            self.assertNotIn("wmu-notifier", json.loads(wsl_hooks.read_text(encoding="utf-8")))
            self.assertNotIn("wmu-notifier", json.loads(win_hooks.read_text(encoding="utf-8")))

    def test_powershell_installs_every_windows_terminal_profile(self) -> None:
        first = self.home / "Documents" / "PowerShell" / "Microsoft.PowerShell_profile.ps1"
        second = self.home / "Documents" / "WindowsPowerShell" / "Microsoft.PowerShell_profile.ps1"
        with mock.patch.object(shells, "_powershell_profile_paths", return_value=[first, second]):
            res = shells.install_shell("powershell")
            self.assertTrue(res.ok)
            self.assertEqual(res.action, "installed")
            self.assertTrue(common.has_marked_block(first))
            self.assertTrue(common.has_marked_block(second))
            un = shells.uninstall_shell("powershell")
            self.assertEqual(un.action, "uninstalled")
        self.assertFalse(common.has_marked_block(first))
        self.assertFalse(common.has_marked_block(second))

    def test_windows_command_omits_unnecessary_quotes(self) -> None:
        self.assertEqual(common._quote_posix_if_needed("/usr/bin/python3"), "/usr/bin/python3")
        self.assertEqual(common._quote_posix_if_needed("/path with spaces/py"), '"/path with spaces/py"')


if __name__ == "__main__":
    unittest.main()
