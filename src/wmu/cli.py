"""Command-line interface for wmu (Wake Me Up)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from wmu import __version__
from wmu.audio import play_sync, spawn_detached, stop_playback
from wmu.config import (
    ACTIVITY_LABELS,
    CHIME_CHOICES,
    VALID_EVENTS,
    activity_chime_label,
    chime_label,
    get_builtin_sounds_dir,
    get_config_path,
    load_config,
    resolve_sound_path,
    save_config,
    set_event_chimes,
    set_nested_value,
)
from wmu.events import (
    append_history,
    consume_agent_elapsed,
    detect_environment,
    bump_agent_turn_token,
    evaluate_event,
    get_current_agent_turn_token,
    load_history,
    mark_notified,
    record_agent_start,
)
from wmu.integrations.agents import (
    AGENT_NAMES,
    get_agent_statuses,
    install_agent,
    uninstall_agent,
)
from wmu.integrations.shells import (
    SHELL_NAMES,
    get_shell_statuses,
    install_shell,
    uninstall_shell,
)
from wmu.presence import check_user_awake


def _post_reply_delay(event: str, config: dict[str, Any], requested: float, *, source: str) -> float:
    """Seconds to wait after a reply or terminal command before checking the mouse.

    Manual `wmu test` stays immediate. Every other completion waits, then plays
    only if the mouse is inactive.
    """
    if source == "test" or requested > 0:
        return max(0.0, requested)
    if event in ("cmd_done", "cmd_failed"):
        return max(0.0, float(config.get("agent_after_reply_delay", 10.0) or 0.0))
    if event == "agent_done" and str(config.get("agent_trigger_mode", "delay_after_reply")) == "delay_after_reply":
        return max(0.0, float(config.get("agent_after_reply_delay", 10.0) or 0.0))
    return 0.0


def _dispatch_notification(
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
    sync: bool = False,
    check_presence: bool = True,
    delay_seconds: float = 0.0,
    turn_token: str = "",
    mark_cooldown: bool = True,
) -> int:
    decision = evaluate_event(
        event,
        config,
        duration=duration,
        exit_code=exit_code,
        source=source,
        command=command,
        label=label,
        force=force,
        from_shell_hook=from_shell_hook,
    )
    delay_seconds = _post_reply_delay(event, config, delay_seconds, source=source)

    if not decision.should_notify:
        append_history(
            event=event,
            status=f"suppressed:{decision.reason}",
            source=source,
            duration=duration,
            exit_code=exit_code,
            label=decision.label,
        )
        return 0

    sound_path, warning = resolve_sound_path(event, config)
    if mark_cooldown:
        mark_notified(event)

    if sync:
        result = play_sync(
            sound_path,
            config,
            check_presence=check_presence,
            delay_seconds=delay_seconds,
            turn_token=turn_token,
        )
        detail = result.detail
        if warning:
            detail = f"{detail}; {warning}".strip("; ")
        append_history(
            event=event,
            status=result.status,
            source=source,
            duration=duration,
            exit_code=exit_code,
            label=decision.label,
            detail=detail,
        )
        print(f"status={result.status} backend={result.backend} sound={sound_path}")
        if detail:
            print(f"detail={detail}")
        return 0 if result.status != "error" else 1

    spawn_detached(
        event,
        sound_path,
        check_presence=check_presence,
        source=source,
        duration=duration,
        exit_code=exit_code,
        label=decision.label,
        warning=warning,
        delay_seconds=delay_seconds,
        turn_token=turn_token,
    )
    return 0


def _cmd_notify(args: argparse.Namespace) -> int:
    config = load_config()
    return _dispatch_notification(
        args.event,
        config,
        duration=args.duration,
        exit_code=args.exit_code,
        source=args.source,
        command=args.command or "",
        label=args.label or "",
        force=args.force,
        from_shell_hook=args.from_shell_hook,
        sync=args.sync,
        check_presence=not args.ignore_presence,
    )


def _handle_agent_hook(agent: str, payload: dict[str, Any], config: dict[str, Any]) -> None:
    event_name = str(
        payload.get("hookEventName")
        or payload.get("hook_event_name")
        or payload.get("event")
        or payload.get("type")
        or ""
    ).strip()
    session_id = str(
        payload.get("conversationId")
        or payload.get("conversation_id")
        or payload.get("session_id")
        or payload.get("thread-id")
        or "default"
    )
    label = str(
        payload.get("lastUserInput")
        or payload.get("prompt")
        or payload.get("last-assistant-message")
        or agent
    ).strip()[:80]

    # Start-of-turn events: record timestamp to measure total response wait time
    if event_name == "PreInvocation":
        inv_num = payload.get("invocationNum", 0)
        if inv_num in (0, "0", None):
            record_agent_start(agent, session_id)
        return

    if event_name in ("UserPromptSubmit", "beforeSubmitPrompt", "BeforeAgent"):
        record_agent_start(agent, session_id)
        return

    if event_name == "SessionStart":
        return

    # Attention / waiting-for-input events
    if event_name in ("Notification",):
        _dispatch_notification(
            "agent_attention",
            config,
            source=agent,
            label=str(payload.get("message") or label),
            check_presence=True,
        )
        return

    # Cursor has no "approval card is showing" hook. A shell or MCP call is the
    # moment that card usually appears. Start the same post-reply countdown, and
    # cancel it if the call finishes before the wait is over.
    if event_name in ("beforeShellExecution", "beforeMCPExecution"):
        if not get_current_agent_turn_token():
            bump_agent_turn_token()
        delay_seconds = max(0.0, float(config.get("agent_after_reply_delay", 10.0) or 0.0))
        tool_label = str(payload.get("command") or payload.get("tool_name") or "needs you").strip()[:80]
        _dispatch_notification(
            "agent_attention",
            config,
            source=agent,
            label=tool_label or "needs you",
            check_presence=True,
            delay_seconds=delay_seconds,
            turn_token=get_current_agent_turn_token(),
            mark_cooldown=False,
        )
        return

    if event_name in ("afterShellExecution", "afterMCPExecution"):
        bump_agent_turn_token()
        return

    # Stop / turn-complete events
    if event_name in ("Stop", "stop", "afterAgentResponse", "AfterAgent", "agent-turn-complete"):
        reason = str(payload.get("terminationReason") or payload.get("stopReason") or "").upper()
        if reason == "USER_CANCELED":
            return
        elapsed = consume_agent_elapsed(agent, session_id)
        event_key = "agent_attention" if reason == "ERROR" else "agent_done"
        delay_seconds = 0.0
        turn_token = ""
        if event_key == "agent_done" and str(config.get("agent_trigger_mode", "delay_after_reply")) == "delay_after_reply":
            delay_seconds = max(0.0, float(config.get("agent_after_reply_delay", 10.0) or 0.0))
            turn_token = get_current_agent_turn_token()
        _dispatch_notification(
            event_key,
            config,
            duration=elapsed,
            source=agent,
            label=label,
            check_presence=True,
            delay_seconds=delay_seconds,
            turn_token=turn_token,
        )


def _cmd_hook(args: argparse.Namespace) -> int:
    # Hooks MUST fail open and always emit valid JSON `{}` with exit code 0.
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if isinstance(payload, dict):
            config = load_config()
            _handle_agent_hook(args.agent, payload, config)
    except Exception:
        pass
    sys.stdout.write("{}\n")
    sys.stdout.flush()
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("wmu run: missing command", file=sys.stderr)
        return 2

    env = os.environ.copy()
    env["WMU_ACTIVE"] = "1"

    started = time.monotonic()
    try:
        proc = subprocess.run(cmd, env=env, check=False)
        rc = proc.returncode
    except FileNotFoundError:
        print(f"wmu run: command not found: {cmd[0]}", file=sys.stderr)
        rc = 127
    except KeyboardInterrupt:
        rc = 130
    elapsed = round(time.monotonic() - started, 2)

    if rc != 130:
        event = "cmd_done" if rc == 0 else "cmd_failed"
        config = load_config()
        _dispatch_notification(
            event,
            config,
            duration=elapsed,
            exit_code=rc,
            source="wmu_run",
            command=" ".join(cmd),
            check_presence=not args.ignore_presence,
        )
    return rc


def _cmd_test(args: argparse.Namespace) -> int:
    config = load_config()
    return _dispatch_notification(
        args.event,
        config,
        source="test",
        label=f"manual test ({args.event})",
        force=True,
        sync=True,
        check_presence=not args.ignore_presence,
    )


def _cmd_presence(args: argparse.Namespace) -> int:
    config = load_config()
    res = check_user_awake(config)
    print(f"awake={res.awake} status={res.status} detail={res.detail}")
    return 0


def _set_enabled(enabled: bool) -> int:
    config = load_config()
    config["enabled"] = enabled
    save_config(config)
    if enabled:
        print("wmu is on.")
    else:
        print("wmu is off. Turn it back on with: wmu on")
    return 0


def _cmd_mute(args: argparse.Namespace) -> int:
    return _set_enabled(False)


def _cmd_unmute(args: argparse.Namespace) -> int:
    return _set_enabled(True)


def _cmd_stop(args: argparse.Namespace) -> int:
    stop_playback()
    print("Stop signal sent.")
    return 0


def _cmd_config(args: argparse.Namespace) -> int:
    config = load_config()
    if args.set_kv:
        if "=" not in args.set_kv:
            print("Usage: wmu config --set key=value", file=sys.stderr)
            return 2
        key, raw_val = args.set_kv.split("=", 1)
        try:
            new_val = set_nested_value(config, key.strip(), raw_val.strip())
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        save_config(config)
        print(f"Set {key.strip()} = {new_val!r}")
        return 0

    print(f"Config path: {get_config_path()}")
    print(json.dumps(config, indent=2))
    return 0


def _print_integration_statuses(workspace: Path | None = None) -> None:
    print("Integrations:")
    for item in [*get_agent_statuses(workspace=workspace), *get_shell_statuses()]:
        if item.installed:
            badge = "installed"
        elif item.detected:
            badge = "available"
        else:
            badge = "not found"
        note = f" ({item.note})" if item.note else ""
        print(f"  [{item.kind:<5}] {item.name:<12} {badge:<10} {item.target_path}{note}")


def _parse_setup_choice(
    raw: str,
    rows: list[tuple[str, Any]],
) -> tuple[list[str], list[str]] | None:
    """Turn a setup prompt answer into agent and shell names.

    Empty input installs detected targets. ``all`` installs every listed target.
    ``q`` cancels. A list of numbers installs those rows.
    """
    text = raw.strip().lower()
    if text in {"q", "quit", "n", "no", "cancel"}:
        return None

    if text in {"", "y", "yes", "detected"}:
        chosen = [item for item in rows if item[1].detected and not item[1].installed]
    elif text == "all":
        chosen = list(rows)
    else:
        chosen = []
        seen: set[int] = set()
        for part in text.replace(",", " ").split():
            if not part.isdigit():
                raise ValueError(f"Not a target number: {part}")
            number = int(part)
            if number < 1 or number > len(rows) or number in seen:
                raise ValueError(f"Target number out of range: {number}")
            seen.add(number)
            chosen.append(rows[number - 1])

    agents = [item.name for kind, item in chosen if kind == "agent"]
    shells = [item.name for kind, item in chosen if kind == "shell"]
    return agents, shells


_SETUP_TITLES = {
    "cursor": "Cursor",
    "bash": "WSL terminal",
    "powershell": "Windows Terminal",
    "zsh": "Zsh",
    "clink": "Command Prompt",
    "antigravity": "Antigravity",
    "claude_code": "Claude Code",
    "codex": "Codex",
    "gemini_cli": "Gemini",
}


def _setup_title(name: str) -> str:
    return _SETUP_TITLES.get(name, name)


def _print_setup_menu(rows: list[tuple[str, Any]]) -> None:
    print("wmu setup")
    print()
    width = max(len(_setup_title(item.name)) for _, item in rows)
    for index, (_, item) in enumerate(rows, start=1):
        state = "already on" if item.installed else "not set up"
        print(f"  {index}. {_setup_title(item.name):<{width}}  {state}")
    print()
    print("Press Enter to set up the ones that are off.")
    print("Or type numbers to choose. q cancels.")


def _choose_targets(
    agent_statuses: list[Any],
    shell_statuses: list[Any],
) -> tuple[list[str], list[str]] | None:
    rows: list[tuple[str, Any]] = [
        (kind, item)
        for kind, item in (
            [("agent", item) for item in agent_statuses] + [("shell", item) for item in shell_statuses]
        )
        if item.detected
    ]
    if not rows:
        print("Nothing to set up on this machine.")
        return [], []
    _print_setup_menu(rows)
    try:
        raw = input("\nInstall: ")
    except EOFError:
        print()
        return [item.name for item in agent_statuses if item.detected], [
            item.name for item in shell_statuses if item.detected
        ]
    return _parse_setup_choice(raw, rows)


def _cmd_setup(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).resolve() if args.workspace else None
    if args.list_only:
        _print_integration_statuses(workspace=workspace)
        return 0

    selected_agents = list(args.agent or [])
    selected_shells = list(args.shell or [])
    explicit = bool(selected_agents or selected_shells)

    if not explicit:
        agent_statuses = get_agent_statuses(workspace=workspace)
        shell_statuses = get_shell_statuses()
        interactive = bool(args.choose) or (
            not args.yes
            and not args.all_targets
            and sys.stdin.isatty()
            and sys.stdout.isatty()
        )
        if interactive and not sys.stdin.isatty():
            print("setup --choose needs an interactive terminal. Pass --agent / --shell, or --yes.")
            return 2
        if interactive:
            try:
                chosen = _choose_targets(agent_statuses, shell_statuses)
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
                return 2
            if chosen is None:
                print("Cancelled.")
                return 0
            selected_agents, selected_shells = chosen
            if not selected_agents and not selected_shells:
                print("Already set up.")
                print("wmu is on. Turn it off with `wmu off`.")
                return 0
        else:
            if not sys.stdin.isatty():
                print("Installing detected targets. Run `wmu setup` in a terminal to choose, or pass --yes.")
            selected_agents = [item.name for item in agent_statuses if args.all_targets or item.detected]
            selected_shells = [item.name for item in shell_statuses if args.all_targets or item.detected]

    if not selected_agents and not selected_shells:
        print("No supported IDE agents or shells detected. Use --agent / --shell to target one explicitly.")
        return 0

    if args.dry_run:
        print("Dry run — would install:")
        for name in selected_agents:
            print(f"  agent: {name}")
        for name in selected_shells:
            print(f"  shell: {name}")
        return 0

    had_error = False
    turned_on: list[str] = []
    for name in selected_agents:
        res = install_agent(name, workspace=workspace if name == "antigravity" else None)
        if not res.ok and res.action == "error":
            had_error = True
            print(f"  {_setup_title(res.name)}  failed. {res.message}".rstrip())
        elif res.action == "installed":
            turned_on.append(_setup_title(res.name))

    for name in selected_shells:
        res = install_shell(name)
        if not res.ok and res.action == "error":
            had_error = True
            print(f"  {_setup_title(res.name)}  failed. {res.message}".rstrip())
        elif res.action == "installed":
            turned_on.append(_setup_title(res.name))

    if turned_on:
        print("Turned on:")
        for title in turned_on:
            print(f"  {title}")
    if not args.dry_run:
        print("wmu is on. Turn it off with `wmu off`.")
    return 1 if had_error else 0


def _cmd_uninstall(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).resolve() if args.workspace else None
    selected_agents = list(args.agent or [])
    selected_shells = list(args.shell or [])

    if not selected_agents and not selected_shells:
        selected_agents = list(AGENT_NAMES)
        selected_shells = list(SHELL_NAMES)

    for name in selected_agents:
        res = uninstall_agent(name, workspace=workspace if name == "antigravity" else None)
        if res.action != "skipped":
            print(f"[agent] {res.name:<12} {res.action:<11} {res.path or ''}")

    for name in selected_shells:
        res = uninstall_shell(name)
        if res.action != "skipped":
            print(f"[shell] {res.name:<12} {res.action:<11} {res.path or ''}")

    return 0


def _print_chime_menu(config: dict[str, Any]) -> None:
    print("wmu chime")
    print()
    width = max(len(label) for _event, label in ACTIVITY_LABELS)
    for index, (event, label) in enumerate(ACTIVITY_LABELS, start=1):
        print(f"  {index}. {label:<{width}}  {activity_chime_label(config, event)}")
    print()
    print("Type an activity number, or all.")
    print("q cancels.")


def _preview_chime(config: dict[str, Any], filename: str) -> None:
    play_sync(
        get_builtin_sounds_dir() / filename,
        config,
        check_presence=False,
        delay_seconds=0.0,
    )


def _choose_chime(config: dict[str, Any], *, force_all: bool) -> tuple[str, bool] | None:
    """Hear chimes and return (filename, apply_to_all). None goes back."""
    print()
    for index, (label, _filename) in enumerate(CHIME_CHOICES, start=1):
        print(f"  {index}. {label}")
    print()
    print("Type a number to hear it.")
    if force_all:
        print("Press Enter to use the last one you heard for every activity. q goes back.")
    else:
        print("Press Enter to use the last one for this activity. all uses it for every activity. q goes back.")
    heard: str | None = None
    while True:
        try:
            raw = input("\nChime: ")
        except EOFError:
            print()
            return None
        text = raw.strip().lower()
        if text in {"q", "quit", "cancel"}:
            return None
        if text in {"", "y", "yes"}:
            if heard is None:
                print("Hear a chime first by typing its number.")
                continue
            return heard, force_all
        if text in {"all", "a"}:
            if heard is None:
                print("Hear a chime first by typing its number.")
                continue
            return heard, True
        if text.isdigit():
            number = int(text)
            if number < 1 or number > len(CHIME_CHOICES):
                print("Not a chime number.")
                continue
            label, filename = CHIME_CHOICES[number - 1]
            heard = filename
            _preview_chime(config, filename)
            print(f"Heard {label}.")
            continue
        print("Type a chime number, Enter, all, or q.")


def _cmd_chime(args: argparse.Namespace) -> int:
    del args
    if not sys.stdin.isatty():
        _print_chime_menu(load_config())
        return 0
    while True:
        config = load_config()
        _print_chime_menu(config)
        try:
            raw = input("\nActivity: ")
        except EOFError:
            print()
            return 0
        text = raw.strip().lower()
        if text in {"q", "quit", "cancel"}:
            print("Cancelled.")
            return 0
        force_all = text in {"all", "a"}
        if force_all:
            events = [event for event, _label in ACTIVITY_LABELS]
            target = "every activity"
        elif text.isdigit() and 1 <= int(text) <= len(ACTIVITY_LABELS):
            events = [ACTIVITY_LABELS[int(text) - 1][0]]
            target = ACTIVITY_LABELS[int(text) - 1][1]
        else:
            print("Type an activity number, all, or q.")
            continue
        picked = _choose_chime(config, force_all=force_all)
        if picked is None:
            continue
        filename, apply_all = picked
        if apply_all:
            events = [event for event, _label in ACTIVITY_LABELS]
            target = "every activity"
        set_event_chimes(config, events, filename)
        save_config(config)
        print(f"Using {chime_label(filename)} for {target}.")


def _cmd_status(args: argparse.Namespace) -> int:
    config = load_config()
    env = detect_environment()
    presence = config.get("presence", {})
    print(f"wmu {__version__}")
    print(f"Environment:      {env}")
    print(f"Config:           {get_config_path()}")
    print(f"Enabled:          {config.get('enabled', True)}")
    print(f"Volume / Repeat:  {config.get('volume', 80)}% / {config.get('repeat', 1)}x")
    agent_mode = str(config.get("agent_trigger_mode", "delay_after_reply"))
    if agent_mode == "delay_after_reply":
        print(f"Agent trigger:    {agent_mode} (wait {config.get('agent_after_reply_delay', 10.0)}s after reply)")
    else:
        print(f"Agent trigger:    {agent_mode} (min {config.get('agent_wait_threshold', 10.0)}s)")
    print(
        f"Command trigger:  wait {config.get('agent_after_reply_delay', 10.0)}s after it finishes, "
        f"then chime if idle ({config.get('cmd_filter_mode', 'all')})"
    )
    print(
        f"Presence mode:    {presence.get('mode', 'cursor')} "
        f"(pointer, scrolling, and keyboard; jitter <= {presence.get('jitter_px', 3)}px)"
    )
    print("Sounds:")
    for ev in VALID_EVENTS:
        path, warning = resolve_sound_path(ev, config)
        enabled = config.get("events", {}).get(ev, {}).get("enabled", True)
        state = "on" if enabled else "off"
        warn_suffix = f" [WARNING: {warning}]" if warning else ""
        print(f"  {ev:<16} [{state}] {path}{warn_suffix}")

    _print_integration_statuses()

    history = load_history(limit=5)
    if history:
        print("Recent events:")
        for item in history:
            dur = f" {item['duration']}s" if item.get("duration") is not None else ""
            print(f"  {item.get('timestamp')}  {item.get('event'):<15} {item.get('status')}{dur}  {item.get('label', '')}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wmu", description="Wake Me Up — Windows & WSL2 notification chimes.")
    parser.add_argument("--version", action="version", version=f"wmu {__version__}")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_notify = sub.add_parser("notify", help="Evaluate filters and trigger a chime.")
    p_notify.add_argument("--event", required=True, choices=VALID_EVENTS)
    p_notify.add_argument("--duration", type=float, default=None)
    p_notify.add_argument("--exit-code", type=int, default=None)
    p_notify.add_argument("--source", default="cli")
    p_notify.add_argument("--command", default="")
    p_notify.add_argument("--label", default="")
    p_notify.add_argument("--force", action="store_true")
    p_notify.add_argument("--from-shell-hook", action="store_true")
    p_notify.add_argument("--sync", action="store_true")
    p_notify.add_argument("--ignore-presence", action="store_true")
    p_notify.set_defaults(func=_cmd_notify)

    p_hook = sub.add_parser("hook", help="Handle IDE agent lifecycle hook JSON from stdin.")
    p_hook.add_argument("--agent", default="generic")
    p_hook.set_defaults(func=_cmd_hook)

    p_run = sub.add_parser("run", help="Run a command and notify on finish/failure.")
    p_run.add_argument("--ignore-presence", action="store_true")
    p_run.add_argument("cmd", nargs=argparse.REMAINDER)
    p_run.set_defaults(func=_cmd_run)

    p_test = sub.add_parser("test", help="Play a chime immediately to verify audio.")
    p_test.add_argument("event", nargs="?", default="agent_done", choices=VALID_EVENTS)
    p_test.add_argument("--ignore-presence", action="store_true")
    p_test.set_defaults(func=_cmd_test)

    p_presence = sub.add_parser("presence", help="Test cursor/idle detection right now.")
    p_presence.set_defaults(func=_cmd_presence)

    p_status = sub.add_parser("status", help="Show environment, config, sounds, and history.")
    p_status.set_defaults(func=_cmd_status)

    p_mute = sub.add_parser("mute", help="Turn wmu off.")
    p_mute.set_defaults(func=_cmd_mute)

    p_off = sub.add_parser("off", help="Turn wmu off.")
    p_off.set_defaults(func=_cmd_mute)

    p_unmute = sub.add_parser("unmute", help="Turn wmu on.")
    p_unmute.set_defaults(func=_cmd_unmute)

    p_on = sub.add_parser("on", help="Turn wmu on.")
    p_on.set_defaults(func=_cmd_unmute)

    p_chime = sub.add_parser("chime", help="Pick the chime for each activity.")
    p_chime.set_defaults(func=_cmd_chime)

    p_stop = sub.add_parser("stop", help="Stop an active repeating alarm loop.")
    p_stop.set_defaults(func=_cmd_stop)

    p_cfg = sub.add_parser("config", help="Show or update config values.")
    p_cfg.add_argument("--set", dest="set_kv", default=None, help="Set a dotted key: key=value")
    p_cfg.set_defaults(func=_cmd_config)

    p_setup = sub.add_parser("setup", help="Install IDE agent and shell hooks.")
    p_setup.add_argument("--list", dest="list_only", action="store_true", help="List detected integrations without modifying anything.")
    p_setup.add_argument("--agent", action="append", choices=AGENT_NAMES, help="Install specific IDE agent hook(s).")
    p_setup.add_argument("--shell", action="append", choices=SHELL_NAMES, help="Install specific shell hook(s).")
    p_setup.add_argument("--all", dest="all_targets", action="store_true", help="Install even if not auto-detected.")
    p_setup.add_argument("--yes", action="store_true", help="Install every detected target without prompting.")
    p_setup.add_argument("--choose", action="store_true", help="Show a menu and install only the targets you pick.")
    p_setup.add_argument("--workspace", default=None, help="Install Antigravity hook into <workspace>/.agents/hooks.json.")
    p_setup.add_argument("--dry-run", action="store_true", help="Show what would be installed without writing files.")
    p_setup.set_defaults(func=_cmd_setup)

    p_uninstall = sub.add_parser("uninstall", help="Remove wmu hooks cleanly while keeping unrelated settings.")
    p_uninstall.add_argument("--agent", action="append", choices=AGENT_NAMES, help="Remove specific IDE agent hook(s).")
    p_uninstall.add_argument("--shell", action="append", choices=SHELL_NAMES, help="Remove specific shell hook(s).")
    p_uninstall.add_argument("--workspace", default=None, help="Remove Antigravity hook from <workspace>/.agents/hooks.json.")
    p_uninstall.set_defaults(func=_cmd_uninstall)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
