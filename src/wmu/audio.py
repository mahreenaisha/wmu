"""Windows & WSL2 audio playback engine with detached non-blocking spawning."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from wmu.config import get_pid_path, get_stop_flag_path
from wmu.events import is_windows, is_wsl
from wmu.presence import build_ps_presence_snippet, check_user_awake


@dataclass(frozen=True)
class PlayResult:
    status: str  # "played" | "suppressed" | "stopped" | "error"
    backend: str
    detail: str = ""


def ps_quote(value: str) -> str:
    """Escape a string as a PowerShell single-quoted literal."""
    return "'" + value.replace("'", "''") + "'"


def to_windows_path(path: Path) -> str:
    """Convert a WSL POSIX path to a Windows path via wslpath -w (no-op on Windows)."""
    if is_windows():
        return str(path)
    wslpath = shutil.which("wslpath")
    if wslpath:
        proc = subprocess.run(
            [wslpath, "-w", str(path)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        converted = (proc.stdout or "").strip()
        if proc.returncode == 0 and converted:
            return converted
    return str(path)


def build_ps_play_script(
    win_sound_path: str,
    *,
    volume: int = 80,
    repeat: int = 1,
    repeat_interval: float = 2.0,
    stop_flag_win_path: str = "",
    presence_cfg: dict[str, Any] | None = None,
    delay_seconds: float = 0.0,
    agent_turn_win_path: str = "",
    expected_turn_token: str = "",
) -> str:
    """Build a single PowerShell script that optionally delays, checks presence, and plays audio."""
    vol = max(0.0, min(1.0, volume / 100.0))
    rep = int(repeat)
    interval_ms = max(100, int(repeat_interval * 1000))
    delay_ms = max(0, int(delay_seconds * 1000))
    ext = Path(win_sound_path).suffix.lower()

    lines: list[str] = []
    quoted_sound = ps_quote(win_sound_path)
    quoted_stop = ps_quote(stop_flag_win_path) if stop_flag_win_path else "''"
    quoted_turn_path = ps_quote(agent_turn_win_path) if agent_turn_win_path else "''"
    quoted_turn_tok = ps_quote(expected_turn_token)

    lines.append(f"$soundPath = {quoted_sound}")
    lines.append(f"$stopFlag = {quoted_stop}")
    lines.append(f"$turnFile = {quoted_turn_path}")
    lines.append(f"$expectedTurn = {quoted_turn_tok}")
    lines.append(f"$delayMs = {delay_ms}")
    lines.append(f"$maxRepeat = {rep}")
    lines.append(f"$intervalMs = {interval_ms}")
    lines.append(f"$vol = {vol:.2f}")

    if delay_ms > 0:
        # Wait out the full post-reply delay before any presence decision or playback.
        lines.append("$waited = 0")
        lines.append("while ($waited -lt $delayMs) {")
        lines.append("  if ($stopFlag -and (Test-Path -LiteralPath $stopFlag)) { Write-Output 'WMU_STATUS:stopped'; exit 0 }")
        lines.append("  if ($turnFile -and $expectedTurn -and (Test-Path -LiteralPath $turnFile)) {")
        lines.append("    try { $curTok = (Get-Content -LiteralPath $turnFile -Raw).Trim(); if ($curTok -and $curTok -ne $expectedTurn) { Write-Output 'WMU_STATUS:suppressed:new_prompt'; exit 0 } } catch {}")
        lines.append("  }")
        lines.append("  $step = [Math]::Min(500, $delayMs - $waited)")
        lines.append("  if ($step -lt 1) { break }")
        lines.append("  Start-Sleep -Milliseconds $step")
        lines.append("  $waited += $step")
        lines.append("}")

    # Mouse/input check runs only after the wait, so a chime never starts with the reply.
    if presence_cfg:
        snippet = build_ps_presence_snippet(presence_cfg)
        if snippet:
            lines.append(snippet)

    lines.append("if (-not (Test-Path -LiteralPath $soundPath)) {")
    lines.append("  Write-Output 'WMU_STATUS:error:sound_not_found'")
    lines.append("  exit 1")
    lines.append("}")

    use_soundplayer = ext == ".wav" and volume >= 100
    lines.append("$count = 0")
    lines.append("while ($true) {")
    lines.append("  if ($stopFlag -and (Test-Path -LiteralPath $stopFlag)) {")
    lines.append("    Write-Output 'WMU_STATUS:stopped'")
    lines.append("    exit 0")
    lines.append("  }")

    if use_soundplayer:
        lines.append("  $player = New-Object System.Media.SoundPlayer $soundPath")
        lines.append("  $player.Load()")
        lines.append("  $player.PlaySync()")
    else:
        lines.append("  Add-Type -AssemblyName PresentationCore")
        lines.append("  $mp = New-Object System.Windows.Media.MediaPlayer")
        lines.append("  $mp.Volume = $vol")
        lines.append("  $mp.Open([Uri]::new($soundPath))")
        lines.append("  $wait = 0")
        lines.append("  while (-not $mp.NaturalDuration.HasTimeSpan -and $wait -lt 3000) {")
        lines.append("    Start-Sleep -Milliseconds 50; $wait += 50")
        lines.append("  }")
        lines.append("  $durMs = if ($mp.NaturalDuration.HasTimeSpan) { [int]$mp.NaturalDuration.TimeSpan.TotalMilliseconds } else { 3000 }")
        lines.append("  $mp.Play()")
        lines.append("  $elapsed = 0")
        lines.append("  while ($elapsed -lt ($durMs + 150)) {")
        lines.append("    if ($stopFlag -and (Test-Path -LiteralPath $stopFlag)) { $mp.Stop(); $mp.Close(); Write-Output 'WMU_STATUS:stopped'; exit 0 }")
        lines.append("    Start-Sleep -Milliseconds 100; $elapsed += 100")
        lines.append("  }")
        lines.append("  $mp.Stop()")
        lines.append("  $mp.Close()")

    lines.append("  $count += 1")
    lines.append("  if ($maxRepeat -gt 0 -and $count -ge $maxRepeat) { break }")
    lines.append("  $slept = 0")
    lines.append("  while ($slept -lt $intervalMs) {")
    lines.append("    if ($stopFlag -and (Test-Path -LiteralPath $stopFlag)) { Write-Output 'WMU_STATUS:stopped'; exit 0 }")
    lines.append("    Start-Sleep -Milliseconds 100; $slept += 100")
    lines.append("  }")
    lines.append("}")
    lines.append("Write-Output 'WMU_STATUS:played'")
    return "\n".join(lines) + "\n"


def _parse_ps_output(stdout: str, returncode: int, stderr: str) -> PlayResult:
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("WMU_STATUS:suppressed:"):
            return PlayResult("suppressed", "powershell", line[len("WMU_STATUS:suppressed:"):])
        if line == "WMU_STATUS:played":
            return PlayResult("played", "powershell", "")
        if line == "WMU_STATUS:stopped":
            return PlayResult("stopped", "powershell", "stopped by user")
        if line.startswith("WMU_STATUS:error:"):
            return PlayResult("error", "powershell", line[len("WMU_STATUS:error:"):])

    if returncode == 0:
        return PlayResult("played", "powershell", "")
    return PlayResult("error", "powershell", (stderr or stdout).strip()[:200])


def _wait_delay_windows_native(
    delay_seconds: float,
    *,
    stop_flag: Path,
    turn_token: str,
) -> PlayResult | None:
    """Wait delay_seconds on native Windows, cancelling only for stop or a new prompt."""
    from wmu.config import get_agent_turn_path

    turn_path = get_agent_turn_path()
    waited = 0.0
    while waited < delay_seconds:
        if stop_flag.exists():
            return PlayResult("stopped", "win_ctypes", "stopped by user")
        if turn_token and turn_path.is_file():
            try:
                cur_tok = turn_path.read_text(encoding="utf-8").strip()
                if cur_tok and cur_tok != turn_token:
                    return PlayResult("suppressed", "win_ctypes", "new_prompt")
            except OSError:
                pass
        step = min(0.5, delay_seconds - waited)
        if step <= 0:
            break
        time.sleep(step)
        waited += step
    return None


def _play_windows_native(
    sound_path: Path,
    config: dict[str, Any],
    *,
    check_presence: bool,
    stop_flag: Path,
    delay_seconds: float = 0.0,
    turn_token: str = "",
) -> PlayResult:
    if delay_seconds > 0:
        early = _wait_delay_windows_native(
            delay_seconds,
            stop_flag=stop_flag,
            turn_token=turn_token,
        )
        if early is not None:
            return early
    if check_presence:
        presence = check_user_awake(config)
        if presence.awake:
            return PlayResult("suppressed", "win_ctypes", f"{presence.status}:{presence.detail}")

    volume = int(config.get("volume", 80))
    repeat = int(config.get("repeat", 1))
    interval = float(config.get("repeat_interval", 2.0))

    # Fast stdlib path for .wav at full volume
    if sound_path.suffix.lower() == ".wav" and volume >= 100:
        import winsound  # type: ignore[import-not-found]

        count = 0
        while True:
            if stop_flag.exists():
                return PlayResult("stopped", "winsound", "stopped by user")
            winsound.PlaySound(str(sound_path), winsound.SND_FILENAME)
            count += 1
            if repeat > 0 and count >= repeat:
                return PlayResult("played", "winsound", "")
            slept = 0.0
            while slept < interval:
                if stop_flag.exists():
                    return PlayResult("stopped", "winsound", "stopped by user")
                time.sleep(0.1)
                slept += 0.1

    # PowerShell MediaPlayer path for .mp3/.ogg or custom volume
    ps = shutil.which("powershell.exe") or shutil.which("powershell")
    if not ps:
        if delay_seconds > 0:
            time.sleep(delay_seconds)
        sys.stdout.write("\a")
        sys.stdout.flush()
        return PlayResult("played", "bell", "powershell not found; used terminal bell")

    script = build_ps_play_script(
        str(sound_path),
        volume=volume,
        repeat=repeat,
        repeat_interval=interval,
        stop_flag_win_path=str(stop_flag),
        presence_cfg=None,
    )
    proc = subprocess.run(
        [ps, "-NoProfile", "-NonInteractive", "-STA", "-Command", script],
        capture_output=True,
        text=True,
        check=False,
    )
    return _parse_ps_output(proc.stdout or "", proc.returncode, proc.stderr or "")


def _play_wsl_bridge(
    sound_path: Path,
    config: dict[str, Any],
    *,
    check_presence: bool,
    stop_flag: Path,
    delay_seconds: float = 0.0,
    turn_token: str = "",
) -> PlayResult:
    from wmu.config import get_agent_turn_path

    ps = shutil.which("powershell.exe")
    if not ps:
        if delay_seconds > 0:
            time.sleep(delay_seconds)
        sys.stdout.write("\a")
        sys.stdout.flush()
        return PlayResult("played", "bell", "powershell.exe not found; used terminal bell")

    win_sound = to_windows_path(sound_path)
    win_stop = to_windows_path(stop_flag)
    win_turn = to_windows_path(get_agent_turn_path()) if turn_token else ""
    presence_cfg = config.get("presence", {}) if check_presence else None
    script = build_ps_play_script(
        win_sound,
        volume=int(config.get("volume", 80)),
        repeat=int(config.get("repeat", 1)),
        repeat_interval=float(config.get("repeat_interval", 2.0)),
        stop_flag_win_path=win_stop,
        presence_cfg=presence_cfg,
        delay_seconds=delay_seconds,
        agent_turn_win_path=win_turn,
        expected_turn_token=turn_token,
    )
    proc = subprocess.run(
        [ps, "-NoProfile", "-NonInteractive", "-STA", "-Command", script],
        capture_output=True,
        text=True,
        check=False,
    )
    return _parse_ps_output(proc.stdout or "", proc.returncode, proc.stderr or "")


def play_sync(
    sound_path: Path,
    config: dict[str, Any],
    *,
    check_presence: bool = True,
    delay_seconds: float = 0.0,
    turn_token: str = "",
) -> PlayResult:
    """Play sound synchronously (with optional post-reply delay and presence check)."""
    stop_flag = get_stop_flag_path()
    try:
        stop_flag.unlink(missing_ok=True)
    except OSError:
        pass

    try:
        if is_windows():
            return _play_windows_native(
                sound_path,
                config,
                check_presence=check_presence,
                stop_flag=stop_flag,
                delay_seconds=delay_seconds,
                turn_token=turn_token,
            )
        if is_wsl():
            return _play_wsl_bridge(
                sound_path,
                config,
                check_presence=check_presence,
                stop_flag=stop_flag,
                delay_seconds=delay_seconds,
                turn_token=turn_token,
            )
        if delay_seconds > 0:
            time.sleep(delay_seconds)
        sys.stdout.write("\a")
        sys.stdout.flush()
        return PlayResult("played", "bell", "non-Windows/WSL environment; used terminal bell")
    except Exception as exc:
        return PlayResult("error", "exception", str(exc)[:200])


def spawn_detached(
    event: str,
    sound_path: Path,
    *,
    check_presence: bool = True,
    source: str = "cli",
    duration: float | None = None,
    exit_code: int | None = None,
    label: str = "",
    warning: str | None = None,
    delay_seconds: float = 0.0,
    turn_token: str = "",
) -> None:
    """Launch detached playback worker so hooks and shell prompts return immediately."""
    payload = json.dumps(
        {
            "event": event,
            "sound_path": str(sound_path),
            "check_presence": check_presence,
            "source": source,
            "duration": duration,
            "exit_code": exit_code,
            "label": label,
            "warning": warning or "",
            "delay_seconds": delay_seconds,
            "turn_token": turn_token,
        }
    )
    cmd = [sys.executable, "-m", "wmu._play", payload]
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if is_windows():
        creationflags = 0x00000008 | 0x08000000  # DETACHED_PROCESS | CREATE_NO_WINDOW
        kwargs["creationflags"] = creationflags
    else:
        kwargs["start_new_session"] = True

    subprocess.Popen(cmd, **kwargs)


def stop_playback() -> bool:
    """Signal any active repeating alarm loop to stop."""
    stop_flag = get_stop_flag_path()
    stop_flag.parent.mkdir(parents=True, exist_ok=True)
    stop_flag.write_text("stop\n", encoding="utf-8")

    pid_path = get_pid_path()
    stopped_pid = False
    if pid_path.is_file():
        try:
            pid = int(pid_path.read_text(encoding="utf-8").strip())
            if is_windows():
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True,
                    check=False,
                )
            else:
                os.killpg(pid, signal.SIGTERM)
            stopped_pid = True
        except (OSError, ValueError):
            pass
        try:
            pid_path.unlink(missing_ok=True)
        except OSError:
            pass
    return stopped_pid or stop_flag.exists()
