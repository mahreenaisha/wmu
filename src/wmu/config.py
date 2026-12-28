"""Configuration management for wmu (Windows & WSL2)."""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

BUILTIN_PREFIX = "builtin:"
VALID_EVENTS = ("agent_done", "agent_attention", "cmd_done", "cmd_failed")
# (display name, bundled filename). The menu plays these so a person can pick by ear.
CHIME_CHOICES: tuple[tuple[str, str], ...] = (
    ("Rising bell", "agent_done.wav"),
    ("Double ping", "agent_attention.wav"),
    ("Two notes", "cmd_done.wav"),
    ("Low tone", "cmd_failed.wav"),
)
# (event key, display name). "Needs you" covers an approval card and a command waiting at a prompt.
ACTIVITY_LABELS: tuple[tuple[str, str], ...] = (
    ("agent_done", "IDE finished a reply"),
    ("agent_attention", "Needs you"),
    ("cmd_done", "Command finished"),
    ("cmd_failed", "Command failed"),
)
VALID_PRESENCE_MODES = ("cursor", "input", "always")
VALID_CMD_FILTER_MODES = ("all", "install_only")

DEFAULT_INSTALL_PATTERNS: list[str] = [
    r"^(?:apt|apt-get)\s+(?:install|upgrade|dist-upgrade|full-upgrade|update)\b",
    r"^(?:pip|pip3)\s+install\b",
    r"^uv\s+(?:pip\s+install|add|sync|tool\s+install)\b",
    r"^(?:npm|pnpm|yarn|bun)\s+(?:install|i|add|update|upgrade)\b",
    r"^cargo\s+(?:install|build|fetch|update)\b",
    r"^go\s+(?:get|install|mod\s+download)\b",
    r"^(?:winget|choco|scoop)\s+(?:install|upgrade|update)\b",
    r"^(?:curl|wget)\b",
    r"^git\s+(?:clone|fetch|pull)\b",
    r"^docker\s+(?:pull|build)\b",
]

DEFAULT_IGNORED_COMMANDS: list[str] = [
    "vim",
    "nvim",
    "vi",
    "nano",
    "less",
    "more",
    "man",
    "ssh",
    "htop",
    "top",
    "btop",
    "tmux",
    "screen",
    "python",
    "python3",
    "node",
    "irb",
    "sqlite3",
    "psql",
    "wmu",
]

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
    "volume": 80,
    "repeat": 1,
    "repeat_interval": 2.0,
    "cooldown_seconds": 3.0,
    "agent_trigger_mode": "delay_after_reply",
    "agent_after_reply_delay": 10.0,
    "agent_wait_threshold": 10.0,
    "cmd_threshold": 0.0,
    "cmd_filter_mode": "all",
    "install_patterns": DEFAULT_INSTALL_PATTERNS,
    "ignored_commands": DEFAULT_IGNORED_COMMANDS,
    "presence": {
        "mode": "cursor",
        "sample_ms": 400,
        "jitter_px": 3,
        "idle_seconds": 10.0,
    },
    "quiet_hours": {
        "enabled": False,
        "start": "23:00",
        "end": "07:00",
    },
    "events": {
        "agent_done": {
            "enabled": True,
            "sound": f"{BUILTIN_PREFIX}agent_done.wav",
        },
        "agent_attention": {
            "enabled": True,
            "sound": f"{BUILTIN_PREFIX}agent_attention.wav",
        },
        "cmd_done": {
            "enabled": True,
            "sound": f"{BUILTIN_PREFIX}cmd_done.wav",
        },
        "cmd_failed": {
            "enabled": True,
            "sound": f"{BUILTIN_PREFIX}cmd_failed.wav",
        },
    },
}


def get_config_dir() -> Path:
    """Return the wmu configuration directory (supports WMU_CONFIG_DIR override)."""
    override = os.environ.get("WMU_CONFIG_DIR")
    if override:
        return Path(override).expanduser()

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "wmu"
        return Path.home() / "AppData" / "Roaming" / "wmu"

    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / "wmu"
    return Path.home() / ".config" / "wmu"


def get_config_path() -> Path:
    return get_config_dir() / "config.json"


def get_state_path() -> Path:
    return get_config_dir() / "state.json"


def get_history_path() -> Path:
    return get_config_dir() / "history.json"


def get_sounds_dir() -> Path:
    return get_config_dir() / "sounds"


def get_builtin_sounds_dir() -> Path:
    return Path(__file__).resolve().parent / "sounds"


def get_pid_path() -> Path:
    return get_config_dir() / "player.pid"


def get_stop_flag_path() -> Path:
    return get_config_dir() / "stop.flag"


def get_agent_turn_path() -> Path:
    return get_config_dir() / "agent_turn.ts"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def atomic_write_json(path: Path, data: Any) -> None:
    """Atomically write JSON to path using a temp file in the same directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_json(path: Path, default: Any) -> Any:
    """Load JSON safely, returning a copy of default if missing or malformed."""
    if not path.is_file():
        return copy.deepcopy(default)
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return copy.deepcopy(default)


def load_config() -> dict[str, Any]:
    """Load user config deep-merged with DEFAULT_CONFIG."""
    raw = load_json(get_config_path(), {})
    if not isinstance(raw, dict):
        return copy.deepcopy(DEFAULT_CONFIG)
    return _deep_merge(DEFAULT_CONFIG, raw)


def save_config(config: dict[str, Any]) -> Path:
    """Persist config atomically and return the path written."""
    path = get_config_path()
    atomic_write_json(path, config)
    return path


def set_nested_value(config: dict[str, Any], dotted_key: str, raw_value: str) -> Any:
    """Set a dotted config key using simple type coercion (bool/int/float/json/str)."""
    parts = dotted_key.split(".")
    if not parts or any(not p for p in parts):
        raise ValueError(f"Invalid config key: {dotted_key!r}")

    parsed: Any
    lowered = raw_value.lower()
    if lowered == "true":
        parsed = True
    elif lowered == "false":
        parsed = False
    else:
        try:
            parsed = json.loads(raw_value)
        except json.JSONDecodeError:
            parsed = raw_value

    target = config
    for part in parts[:-1]:
        if part not in target or not isinstance(target[part], dict):
            target[part] = {}
        target = target[part]
    target[parts[-1]] = parsed
    return parsed


def chime_label(spec: str) -> str:
    """Return the display name for a bundled chime spec or filename."""
    name = spec[len(BUILTIN_PREFIX) :] if spec.startswith(BUILTIN_PREFIX) else spec
    filename = Path(name).name
    for label, bundled in CHIME_CHOICES:
        if bundled == filename:
            return label
    return filename or spec


def activity_chime_label(config: dict[str, Any], event: str) -> str:
    spec = str(config.get("events", {}).get(event, {}).get("sound") or f"{BUILTIN_PREFIX}{event}.wav")
    return chime_label(spec)


def set_event_chimes(config: dict[str, Any], events: list[str], filename: str) -> None:
    """Point each event at a bundled chime, keeping its other settings."""
    known = {event for event, _label in ACTIVITY_LABELS}
    spec = f"{BUILTIN_PREFIX}{filename}"
    stored = config.setdefault("events", {})
    for event in events:
        if event not in known:
            raise ValueError(f"Unknown activity: {event}")
        slot = stored.get(event)
        if not isinstance(slot, dict):
            slot = {}
            stored[event] = slot
        slot["sound"] = spec


def list_builtin_sounds() -> list[str]:
    sounds_dir = get_builtin_sounds_dir()
    if not sounds_dir.is_dir():
        return []
    return sorted(p.name for p in sounds_dir.iterdir() if p.suffix.lower() == ".wav")


def resolve_sound_path(event: str, config: dict[str, Any]) -> tuple[Path, str | None]:
    """Resolve the audio file path for an event, falling back to the bundled default.

    Returns (resolved_path, warning_message_or_none).
    """
    event_cfg = config.get("events", {}).get(event, {})
    spec = str(event_cfg.get("sound") or f"{BUILTIN_PREFIX}{event}.wav")
    builtin_default = get_builtin_sounds_dir() / f"{event}.wav"

    if spec.startswith(BUILTIN_PREFIX):
        filename = spec[len(BUILTIN_PREFIX):]
        candidate = get_builtin_sounds_dir() / filename
        if candidate.is_file():
            return candidate, None
        return builtin_default, f"Missing built-in sound '{filename}', using default."

    candidate = Path(spec).expanduser()
    if candidate.is_file():
        return candidate, None
    return builtin_default, f"Missing custom sound '{candidate}', falling back to default."
