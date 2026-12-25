"""Detached worker entrypoint invoked via `python -m wmu._play <json-payload>`."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from wmu.audio import play_sync
from wmu.config import get_pid_path, load_config
from wmu.events import append_history


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        return 1

    try:
        payload = json.loads(args[0])
    except json.JSONDecodeError:
        return 1

    pid_path = get_pid_path()
    try:
        pid_path.parent.mkdir(parents=True, exist_ok=True)
        pid_path.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass

    try:
        config = load_config()
        sound_path = Path(str(payload["sound_path"]))
        result = play_sync(
            sound_path,
            config,
            check_presence=bool(payload.get("check_presence", True)),
            delay_seconds=float(payload.get("delay_seconds", 0.0) or 0.0),
            turn_token=str(payload.get("turn_token", "")),
        )
        detail = result.detail
        warning = str(payload.get("warning") or "")
        if warning:
            detail = f"{detail}; {warning}".strip("; ")
        append_history(
            event=str(payload.get("event", "unknown")),
            status=result.status,
            source=str(payload.get("source", "cli")),
            duration=payload.get("duration"),
            exit_code=payload.get("exit_code"),
            label=str(payload.get("label", "")),
            detail=detail,
        )
        return 0 if result.status != "error" else 1
    finally:
        try:
            pid_path.unlink(missing_ok=True)
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
