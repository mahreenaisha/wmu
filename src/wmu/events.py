"""Event evaluation, agent wait-time tracking, cooldown, quiet hours, and history."""

from __future__ import annotations

import datetime as dt
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from wmu.config import atomic_write_json, get_agent_turn_path, get_history_path, get_state_path, load_json

MAX_HISTORY_ENTRIES = 50
AGENT_START_MAX_AGE_SECONDS = 7200.0
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")


@dataclass(frozen=True)
class EventDecision:
    should_notify: bool
    event: str
    reason: str
    duration: float | None = None
    exit_code: int | None = None
    source: str = "cli"
    label: str = ""


def is_windows() -> bool:
    return sys.platform == "win32"


def is_wsl() -> bool:
    """Return True when running inside WSL/WSL2."""
    if sys.platform == "win32":
        return False
    proc_version = Path("/proc/version")
    try:
        text = proc_version.read_text(encoding="utf-8", errors="ignore").lower()
    except OSError:
        return False
    return "microsoft" in text


def detect_environment() -> str:
    if is_windows():
        return "windows"
    if is_wsl():
        return "wsl"
    return "other"


def _load_state() -> dict[str, Any]:
    state = load_json(get_state_path(), {})
    if not isinstance(state, dict):
        return {}
    return state


def _save_state(state: dict[str, Any]) -> None:
    atomic_write_json(get_state_path(), state)


def record_agent_start(source: str, session_id: str, timestamp: float | None = None) -> None:
    """Record when an IDE agent turn started so Stop can compute wait time / cancel stale alerts."""
    now = time.time() if timestamp is None else timestamp
    state = _load_state()
    starts = state.setdefault("agent_starts", {})
    _prune_stale_starts(starts, now)
    key = f"{source}:{session_id or 'default'}"
    starts[key] = now
    _save_state(state)
    try:
        turn_path = get_agent_turn_path()
        turn_path.parent.mkdir(parents=True, exist_ok=True)
        turn_path.write_text(f"{now:.6f}\n", encoding="utf-8")
    except OSError:
        pass


def get_current_agent_turn_token() -> str:
    """Return the current agent turn timestamp token (empty string if unset)."""
    try:
        return get_agent_turn_path().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def bump_agent_turn_token() -> str:
    """Change the turn token so a countdown started under the old token is cancelled."""
    token = f"{time.time():.6f}"
    try:
        turn_path = get_agent_turn_path()
        turn_path.parent.mkdir(parents=True, exist_ok=True)
        turn_path.write_text(f"{token}\n", encoding="utf-8")
    except OSError:
        return ""
    return token


def consume_agent_elapsed(
    source: str,
    session_id: str,
    timestamp: float | None = None,
    max_age_seconds: float = AGENT_START_MAX_AGE_SECONDS,
) -> float | None:
    """Return elapsed seconds since record_agent_start and remove the saved entry."""
    now = time.time() if timestamp is None else timestamp
    state = _load_state()
    starts = state.get("agent_starts", {})
    if not isinstance(starts, dict):
        return None

    key = f"{source}:{session_id or 'default'}"
    started_at = starts.pop(key, None)
    _prune_stale_starts(starts, now, max_age_seconds=max_age_seconds)
    _save_state(state)

    if not isinstance(started_at, (int, float)):
        return None
    elapsed = now - float(started_at)
    if elapsed < 0 or elapsed > max_age_seconds:
        return None
    return round(elapsed, 2)


def _prune_stale_starts(
    starts: dict[str, Any],
    now: float,
    max_age_seconds: float = AGENT_START_MAX_AGE_SECONDS,
) -> None:
    stale_keys = [
        key
        for key, ts in starts.items()
        if not isinstance(ts, (int, float)) or (now - float(ts)) > max_age_seconds or (now - float(ts)) < 0
    ]
    for key in stale_keys:
        starts.pop(key, None)


def _parse_hhmm(value: str) -> int | None:
    parts = value.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def is_quiet_hours(config: dict[str, Any], now: dt.datetime | None = None) -> bool:
    qh = config.get("quiet_hours", {})
    if not qh.get("enabled", False):
        return False
    start = _parse_hhmm(str(qh.get("start", "23:00")))
    end = _parse_hhmm(str(qh.get("end", "07:00")))
    if start is None or end is None or start == end:
        return False

    current = now or dt.datetime.now()
    cur_min = current.hour * 60 + current.minute
    if start < end:
        return start <= cur_min < end
    return cur_min >= start or cur_min < end


def extract_base_command(command: str) -> str:
    """Extract the effective executable name from a shell command line."""
    tokens = command.strip().split()
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if _ENV_ASSIGN_RE.match(tok):
            idx += 1
            continue
        base = tok.replace("\\", "/").rsplit("/", 1)[-1].lower()
        for ext in (".exe", ".cmd", ".bat", ".ps1"):
            if base.endswith(ext):
                base = base[: -len(ext)]
                break
        if base in ("sudo", "env", "command", "time", "nohup"):
            idx += 1
            continue
        return base
    return ""


def matches_install_pattern(command: str, config: dict[str, Any]) -> bool:
    """Check whether command matches any configured download/install pattern."""
    cleaned = command.strip()
    if not cleaned:
        return False
    # Strip leading sudo/env assignments for pattern matching
    tokens = cleaned.split()
    while tokens and (_ENV_ASSIGN_RE.match(tokens[0]) or tokens[0] in ("sudo", "env")):
        tokens.pop(0)
    normalized = " ".join(tokens)
    for pattern in config.get("install_patterns", []):
        try:
            if re.search(pattern, normalized, flags=re.IGNORECASE):
                return True
        except re.error:
            continue
    return False


_REPL_COMMANDS = {"python", "python3", "node", "irb"}
_REPL_FLAGS_WITH_VALUES = {"-c", "-m", "-W", "-X"}


def _command_tokens(command: str) -> list[str]:
    tokens = command.strip().split()
    while tokens and (_ENV_ASSIGN_RE.match(tokens[0]) or tokens[0] in ("sudo", "env", "command", "time", "nohup")):
        tokens.pop(0)
    return tokens


def _is_bare_interpreter(command: str) -> bool:
    """True when the command is an interactive REPL, not a script or -c/-m run."""
    tokens = _command_tokens(command)
    if len(tokens) < 1:
        return False
    tokens = tokens[1:]
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token in _REPL_FLAGS_WITH_VALUES:
            return False
        if token.startswith("-"):
            index += 1
            continue
        return False
    return True


def is_ignored_command(command: str, config: dict[str, Any]) -> bool:
    base = extract_base_command(command)
    if not base:
        return False
    ignored = {str(item).strip().lower() for item in config.get("ignored_commands", [])}
    if base not in ignored:
        return False
    if base in _REPL_COMMANDS:
        return _is_bare_interpreter(command)
    return True


def is_on_cooldown(event: str, config: dict[str, Any], now: float | None = None) -> bool:
    cooldown = float(config.get("cooldown_seconds", 0.0) or 0.0)
    if cooldown <= 0:
        return False
    ts_now = time.time() if now is None else now
    state = _load_state()
    last_map = state.get("last_notified", {})
    if not isinstance(last_map, dict):
        return False
    last_ts = last_map.get(event)
    if not isinstance(last_ts, (int, float)):
        return False
    return (ts_now - float(last_ts)) < cooldown


def mark_notified(event: str, now: float | None = None) -> None:
    ts_now = time.time() if now is None else now
    state = _load_state()
    last_map = state.setdefault("last_notified", {})
    last_map[event] = ts_now
    _save_state(state)


def evaluate_event(
    event: str,
    config: dict[str, Any],
    *,
    duration: float | None = None,
    exit_code: int | None = None,
    source: str = "cli",
    command: str = "",
    label: str = "",
    force: bool = False,
    from_shell_hook: bool = False,
    now_dt: dt.datetime | None = None,
    now_ts: float | None = None,
) -> EventDecision:
    """Decide whether an event should trigger audio playback right now."""
    display_label = label or command.strip()[:120]

    if from_shell_hook and os.environ.get("WMU_ACTIVE") == "1":
        return EventDecision(False, event, "wrapped_by_wmu_run", duration, exit_code, source, display_label)

    if not force:
        if not config.get("enabled", True):
            return EventDecision(False, event, "muted", duration, exit_code, source, display_label)

        event_cfg = config.get("events", {}).get(event, {})
        if not event_cfg.get("enabled", True):
            return EventDecision(False, event, "event_disabled", duration, exit_code, source, display_label)

        if is_quiet_hours(config, now=now_dt):
            return EventDecision(False, event, "quiet_hours", duration, exit_code, source, display_label)

        if command and is_ignored_command(command, config) and event in ("cmd_done", "cmd_failed", "agent_attention"):
            return EventDecision(False, event, "ignored_command", duration, exit_code, source, display_label)

        if event in ("cmd_done", "cmd_failed"):
            if command and config.get("cmd_filter_mode") == "install_only":
                if not matches_install_pattern(command, config):
                    return EventDecision(False, event, "not_install_command", duration, exit_code, source, display_label)
            threshold = float(config.get("cmd_threshold", 0.0) or 0.0)
            if duration is not None and duration < threshold:
                return EventDecision(False, event, "below_threshold", duration, exit_code, source, display_label)

        elif event == "agent_done":
            mode = str(config.get("agent_trigger_mode", "delay_after_reply"))
            if mode == "wait_threshold":
                threshold = float(config.get("agent_wait_threshold", 10.0) or 0.0)
                if duration is not None and duration < threshold:
                    return EventDecision(False, event, "below_threshold", duration, exit_code, source, display_label)

        if is_on_cooldown(event, config, now=now_ts):
            return EventDecision(False, event, "cooldown", duration, exit_code, source, display_label)

    return EventDecision(True, event, "ok", duration, exit_code, source, display_label)


def append_history(
    *,
    event: str,
    status: str,
    source: str = "cli",
    duration: float | None = None,
    exit_code: int | None = None,
    label: str = "",
    detail: str = "",
) -> None:
    """Append an event entry to the bounded history ring buffer."""
    history = load_json(get_history_path(), [])
    if not isinstance(history, list):
        history = []

    entry = {
        "timestamp": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds"),
        "event": event,
        "status": status,
        "source": source,
        "duration": round(duration, 2) if duration is not None else None,
        "exit_code": exit_code,
        "label": label[:120],
        "detail": detail[:200],
    }
    history.append(entry)
    if len(history) > MAX_HISTORY_ENTRIES:
        history = history[-MAX_HISTORY_ENTRIES:]
    atomic_write_json(get_history_path(), history)


def load_history(limit: int = 20) -> list[dict[str, Any]]:
    history = load_json(get_history_path(), [])
    if not isinstance(history, list):
        return []
    return list(reversed(history[-max(0, limit):]))
