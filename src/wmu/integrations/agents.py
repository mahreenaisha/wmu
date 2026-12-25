"""IDE AI agent lifecycle hook adapters (Antigravity, Claude Code, Cursor, Codex, Gemini CLI)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from wmu.config import atomic_write_json, load_json
from wmu.events import is_windows, is_wsl
from wmu.integrations.common import (
    WMU_ANTIGRAVITY_KEY,
    WMU_HOOK_SIGNATURE_RE,
    backup_file,
    get_windows_user_home_from_wsl,
    get_wmu_posix_command,
    get_wmu_windows_command,
)


@dataclass(frozen=True)
class IntegrationStatus:
    kind: str  # "agent" | "shell"
    name: str
    label: str
    target_path: Path
    detected: bool
    installed: bool
    note: str = ""


@dataclass(frozen=True)
class IntegrationResult:
    name: str
    ok: bool
    action: str  # "installed" | "uninstalled" | "skipped" | "error"
    path: Path | None = None
    backup: Path | None = None
    message: str = ""


def _is_windows_mounted_path(path: Path) -> bool:
    if is_windows():
        return True
    return is_wsl() and str(path).startswith("/mnt/")


def _command_for_path(path: Path, agent: str) -> str:
    base = get_wmu_windows_command() if _is_windows_mounted_path(path) else get_wmu_posix_command()
    return f"{base} hook --agent {agent}"


def _entry_is_wmu(entry: Any) -> bool:
    if isinstance(entry, str):
        return bool(WMU_HOOK_SIGNATURE_RE.search(entry))
    if isinstance(entry, dict):
        if WMU_HOOK_SIGNATURE_RE.search(str(entry.get("command", ""))):
            return True
        nested = entry.get("hooks")
        if isinstance(nested, list):
            return any(_entry_is_wmu(h) for h in nested)
    return False


def _merge_hook_list(existing_list: Any, new_entry: dict[str, Any]) -> list[Any]:
    cleaned = [item for item in (existing_list if isinstance(existing_list, list) else []) if not _entry_is_wmu(item)]
    cleaned.append(new_entry)
    return cleaned


def _remove_hook_list(existing_list: Any) -> list[Any]:
    if not isinstance(existing_list, list):
        return []
    return [item for item in existing_list if not _entry_is_wmu(item)]


def _candidate_homes() -> list[Path]:
    homes = [Path.home()]
    win_home = get_windows_user_home_from_wsl()
    if win_home and win_home not in homes:
        homes.append(win_home)
    return homes


def _pick_agent_home(relative_marker: str) -> Path:
    """Pick the home dir where the agent's config folder exists, preferring Windows host in WSL."""
    override = os.environ.get("WMU_TEST_HOME")
    if override:
        return Path(override)
    homes = _candidate_homes()
    # Prefer the first home that already contains the marker directory
    for home in homes:
        if (home / relative_marker).exists():
            return home
    return homes[0]


def _antigravity_path(workspace: Path | None = None) -> Path:
    if workspace is not None:
        return workspace / ".agents" / "hooks.json"
    return _pick_agent_home(".gemini/config") / ".gemini" / "config" / "hooks.json"


def _antigravity_status(workspace: Path | None = None) -> IntegrationStatus:
    path = _antigravity_path(workspace)
    detected = path.parent.exists() or path.is_file()
    data = load_json(path, {})
    installed = isinstance(data, dict) and WMU_ANTIGRAVITY_KEY in data
    scope = "workspace" if workspace is not None else "global"
    return IntegrationStatus("agent", "antigravity", f"Antigravity ({scope})", path, detected, installed)


def _antigravity_install(workspace: Path | None = None) -> IntegrationResult:
    path = _antigravity_path(workspace)
    backup = backup_file(path)
    data = load_json(path, {})
    if not isinstance(data, dict):
        data = {}
    cmd = _command_for_path(path, "antigravity")
    data[WMU_ANTIGRAVITY_KEY] = {
        "PreInvocation": [{"type": "command", "command": cmd, "timeout": 10}],
        "Stop": [{"type": "command", "command": cmd, "timeout": 10}],
    }
    atomic_write_json(path, data)
    return IntegrationResult("antigravity", True, "installed", path, backup, f"hook cmd: {cmd}")


def _antigravity_uninstall(workspace: Path | None = None) -> IntegrationResult:
    path = _antigravity_path(workspace)
    if not path.is_file():
        return IntegrationResult("antigravity", True, "skipped", path, None, "not installed")
    data = load_json(path, {})
    if not isinstance(data, dict) or WMU_ANTIGRAVITY_KEY not in data:
        return IntegrationResult("antigravity", True, "skipped", path, None, "not installed")
    backup = backup_file(path)
    data.pop(WMU_ANTIGRAVITY_KEY, None)
    atomic_write_json(path, data)
    return IntegrationResult("antigravity", True, "uninstalled", path, backup)


def _grouped_json_hooks_status(name: str, label: str, marker: str, rel_file: str, event_keys: tuple[str, ...]) -> IntegrationStatus:
    path = _pick_agent_home(marker) / rel_file
    detected = (path.parent).exists() or path.is_file()
    data = load_json(path, {})
    hooks = data.get("hooks", {}) if isinstance(data, dict) else {}
    installed = isinstance(hooks, dict) and any(
        any(_entry_is_wmu(e) for e in hooks.get(k, []))
        for k in event_keys
        if isinstance(hooks.get(k), list)
    )
    return IntegrationStatus("agent", name, label, path, detected, installed)


def _grouped_json_hooks_install(name: str, marker: str, rel_file: str, event_keys: tuple[str, ...], *, nested_hooks_wrapper: bool) -> IntegrationResult:
    path = _pick_agent_home(marker) / rel_file
    backup = backup_file(path)
    data = load_json(path, {})
    if not isinstance(data, dict):
        data = {}
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        hooks = {}
        data["hooks"] = hooks

    cmd = _command_for_path(path, name)
    entry: dict[str, Any] = (
        {"matcher": "", "hooks": [{"type": "command", "command": cmd, "timeout": 10}]}
        if nested_hooks_wrapper
        else {"command": cmd, "timeout": 10}
    )
    for key in event_keys:
        hooks[key] = _merge_hook_list(hooks.get(key), entry)

    atomic_write_json(path, data)
    return IntegrationResult(name, True, "installed", path, backup, f"hook cmd: {cmd}")


def _grouped_json_hooks_uninstall(name: str, marker: str, rel_file: str, event_keys: tuple[str, ...]) -> IntegrationResult:
    path = _pick_agent_home(marker) / rel_file
    if not path.is_file():
        return IntegrationResult(name, True, "skipped", path, None, "not installed")
    data = load_json(path, {})
    hooks = data.get("hooks") if isinstance(data, dict) else None
    if not isinstance(hooks, dict):
        return IntegrationResult(name, True, "skipped", path, None, "not installed")

    changed = False
    for key in event_keys:
        if key not in hooks:
            continue
        cleaned = _remove_hook_list(hooks.get(key))
        if cleaned != hooks.get(key):
            changed = True
            if cleaned:
                hooks[key] = cleaned
            else:
                hooks.pop(key, None)

    if not changed:
        return IntegrationResult(name, True, "skipped", path, None, "not installed")

    backup = backup_file(path)
    if not hooks:
        data.pop("hooks", None)
    atomic_write_json(path, data)
    return IntegrationResult(name, True, "uninstalled", path, backup)


def _cursor_status() -> IntegrationStatus:
    path = _pick_agent_home(".cursor") / ".cursor" / "hooks.json"
    detected = path.parent.exists() or path.is_file()
    data = load_json(path, {})
    hooks = data.get("hooks", {}) if isinstance(data, dict) else {}
    installed = isinstance(hooks, dict) and any(
        any(_entry_is_wmu(e) for e in hooks.get(k, []))
        for k in ("beforeSubmitPrompt", "stop")
        if isinstance(hooks.get(k), list)
    )
    return IntegrationStatus("agent", "cursor", "Cursor", path, detected, installed)


def _cursor_install() -> IntegrationResult:
    path = _pick_agent_home(".cursor") / ".cursor" / "hooks.json"
    backup = backup_file(path)
    data = load_json(path, {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("version", 1)
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        hooks = {}
        data["hooks"] = hooks
    cmd = _command_for_path(path, "cursor")
    entry = {"command": cmd}
    for key in ("beforeSubmitPrompt", "stop"):
        hooks[key] = _merge_hook_list(hooks.get(key), entry)
    atomic_write_json(path, data)
    return IntegrationResult("cursor", True, "installed", path, backup, f"hook cmd: {cmd}")


def _cursor_uninstall() -> IntegrationResult:
    return _grouped_json_hooks_uninstall("cursor", ".cursor", ".cursor/hooks.json", ("beforeSubmitPrompt", "stop"))


def _codex_path() -> Path:
    return _pick_agent_home(".codex") / ".codex" / "config.toml"


def _codex_notify_line(path: Path) -> str:
    cmd = _command_for_path(path, "codex")
    return f"notify = {json.dumps(['sh', '-c', cmd] if not _is_windows_mounted_path(path) else ['cmd', '/c', cmd])} # wmu"


def _codex_status() -> IntegrationStatus:
    path = _codex_path()
    detected = path.parent.exists() or path.is_file()
    installed = False
    note = ""
    if path.is_file():
        text = path.read_text(encoding="utf-8", errors="ignore")
        installed = "# wmu" in text and bool(WMU_HOOK_SIGNATURE_RE.search(text))
        if not installed and any(line.lstrip().startswith("notify") for line in text.splitlines()):
            note = "existing notify setting found (will not overwrite)"
    return IntegrationStatus("agent", "codex", "Codex CLI", path, detected, installed, note)


def _codex_install() -> IntegrationResult:
    path = _codex_path()
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    lines = existing.splitlines()
    for line in lines:
        if line.lstrip().startswith("notify") and "# wmu" not in line:
            return IntegrationResult("codex", False, "skipped", path, None, "existing notify setting preserved")

    backup = backup_file(path)
    filtered = [line for line in lines if not ("# wmu" in line and line.lstrip().startswith("notify"))]
    new_line = _codex_notify_line(path)
    # Place top-level notify BEFORE the first TOML table header so it stays root-scoped
    insert_idx = next((i for i, line in enumerate(filtered) if line.lstrip().startswith("[")), len(filtered))
    filtered.insert(insert_idx, new_line)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(filtered).rstrip() + "\n", encoding="utf-8")
    return IntegrationResult("codex", True, "installed", path, backup)


def _codex_uninstall() -> IntegrationResult:
    path = _codex_path()
    if not path.is_file():
        return IntegrationResult("codex", True, "skipped", path, None, "not installed")
    lines = path.read_text(encoding="utf-8").splitlines()
    filtered = [line for line in lines if not ("# wmu" in line and WMU_HOOK_SIGNATURE_RE.search(line))]
    if len(filtered) == len(lines):
        return IntegrationResult("codex", True, "skipped", path, None, "not installed")
    backup = backup_file(path)
    path.write_text(("\n".join(filtered).rstrip() + "\n") if filtered else "", encoding="utf-8")
    return IntegrationResult("codex", True, "uninstalled", path, backup)


AGENT_NAMES = ("antigravity", "claude_code", "cursor", "codex", "gemini_cli")


def get_agent_statuses(*, workspace: Path | None = None) -> list[IntegrationStatus]:
    return [
        _antigravity_status(workspace),
        _grouped_json_hooks_status(
            "claude_code",
            "Claude Code",
            ".claude",
            ".claude/settings.json",
            ("UserPromptSubmit", "Stop", "Notification"),
        ),
        _cursor_status(),
        _codex_status(),
        _grouped_json_hooks_status(
            "gemini_cli",
            "Gemini CLI",
            ".gemini",
            ".gemini/settings.json",
            ("BeforeAgent", "AfterAgent"),
        ),
    ]


def install_agent(name: str, *, workspace: Path | None = None) -> IntegrationResult:
    if name == "antigravity":
        return _antigravity_install(workspace)
    if name == "claude_code":
        return _grouped_json_hooks_install(
            "claude_code",
            ".claude",
            ".claude/settings.json",
            ("UserPromptSubmit", "Stop", "Notification"),
            nested_hooks_wrapper=True,
        )
    if name == "cursor":
        return _cursor_install()
    if name == "codex":
        return _codex_install()
    if name == "gemini_cli":
        return _grouped_json_hooks_install(
            "gemini_cli",
            ".gemini",
            ".gemini/settings.json",
            ("BeforeAgent", "AfterAgent"),
            nested_hooks_wrapper=True,
        )
    return IntegrationResult(name, False, "error", None, None, f"unknown agent: {name}")


def uninstall_agent(name: str, *, workspace: Path | None = None) -> IntegrationResult:
    if name == "antigravity":
        return _antigravity_uninstall(workspace)
    if name == "claude_code":
        return _grouped_json_hooks_uninstall(
            "claude_code",
            ".claude",
            ".claude/settings.json",
            ("UserPromptSubmit", "Stop", "Notification"),
        )
    if name == "cursor":
        return _cursor_uninstall()
    if name == "codex":
        return _codex_uninstall()
    if name == "gemini_cli":
        return _grouped_json_hooks_uninstall(
            "gemini_cli",
            ".gemini",
            ".gemini/settings.json",
            ("BeforeAgent", "AfterAgent"),
        )
    return IntegrationResult(name, False, "error", None, None, f"unknown agent: {name}")
