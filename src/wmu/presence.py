"""Awake / cursor-movement detection for Windows and WSL2 (strictly fail-open)."""

from __future__ import annotations

import ctypes
import math
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Any

from wmu.events import is_windows, is_wsl


@dataclass(frozen=True)
class AwakeCheckResult:
    awake: bool
    status: str  # "idle" | "cursor_moving" | "input_active" | "disabled" | "fail_open"
    detail: str = ""


def cursor_delta(p1: tuple[int, int], p2: tuple[int, int]) -> float:
    """Euclidean distance in pixels between two cursor samples."""
    return math.hypot(p2[0] - p1[0], p2[1] - p1[1])


def is_cursor_moved(p1: tuple[int, int], p2: tuple[int, int], jitter_px: int = 3) -> bool:
    """Return True if movement strictly exceeds jitter tolerance."""
    return cursor_delta(p1, p2) > max(0, int(jitter_px))


def _win_get_cursor_pos() -> tuple[int, int]:
    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    pt = POINT()
    ok = ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))  # type: ignore[attr-defined]
    if not ok:
        raise OSError("GetCursorPos returned 0")
    return (int(pt.x), int(pt.y))


def _win_get_idle_seconds() -> float:
    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    ok = ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii))  # type: ignore[attr-defined]
    if not ok:
        raise OSError("GetLastInputInfo returned 0")
    tick = ctypes.windll.kernel32.GetTickCount()  # type: ignore[attr-defined]
    elapsed_ms = (tick - lii.dwTime) & 0xFFFFFFFF
    return elapsed_ms / 1000.0


def _ps_recent_input_check(idle_seconds: float) -> str:
    """PowerShell that suppresses playback when any input happened recently.

    GetLastInputInfo covers the pointer, wheel and trackpad scrolling, clicks,
    and the keyboard. Cursor coordinates alone miss scrolling in place.
    """
    return (
        "try {\n"
        "  if (-not ([System.Management.Automation.PSTypeName]'WmuIdle').Type) {\n"
        "    Add-Type -TypeDefinition @'\n"
        "using System;\n"
        "using System.Runtime.InteropServices;\n"
        "public static class WmuIdle {\n"
        "  [StructLayout(LayoutKind.Sequential)]\n"
        "  struct LASTINPUTINFO { public uint cbSize; public uint dwTime; }\n"
        "  [DllImport(\"user32.dll\")] static extern bool GetLastInputInfo(ref LASTINPUTINFO plii);\n"
        "  public static double IdleSeconds() {\n"
        "    var lii = new LASTINPUTINFO(); lii.cbSize = (uint)Marshal.SizeOf(typeof(LASTINPUTINFO));\n"
        "    if (!GetLastInputInfo(ref lii)) return 999999.0;\n"
        "    return unchecked((uint)Environment.TickCount - lii.dwTime) / 1000.0;\n"
        "  }\n"
        "}\n"
        "'@ -ErrorAction Stop\n"
        "  }\n"
        f"  if ([WmuIdle]::IdleSeconds() -lt {idle_seconds:.2f}) {{\n"
        "    Write-Output 'WMU_STATUS:suppressed:input_active'\n"
        "    exit 0\n"
        "  }\n"
        "} catch {}\n"
    )


def build_ps_presence_snippet(presence_cfg: dict[str, Any]) -> str:
    """Build a PowerShell snippet that exits early if the user appears awake.

    Outputs 'WMU_STATUS:suppressed:<reason>' and exits 0 when suppressed.
    Fail-open: internal errors are swallowed so audio still plays.
    """
    mode = str(presence_cfg.get("mode", "cursor")).lower()
    if mode == "always":
        return ""

    sample_ms = max(50, min(2000, int(presence_cfg.get("sample_ms", 400))))
    jitter_px = max(0, int(presence_cfg.get("jitter_px", 3)))
    idle_seconds = max(0.5, float(presence_cfg.get("idle_seconds", 10.0)))

    if mode == "input":
        return _ps_recent_input_check(idle_seconds)

    # Default: recent input (scroll, keys, clicks) and then a short cursor sample.
    cursor_sample = (
        "try {\n"
        "  Add-Type -AssemblyName System.Windows.Forms -ErrorAction Stop\n"
        "  $p1 = [System.Windows.Forms.Cursor]::Position\n"
        f"  Start-Sleep -Milliseconds {sample_ms}\n"
        "  $p2 = [System.Windows.Forms.Cursor]::Position\n"
        "  $dx = $p2.X - $p1.X\n"
        "  $dy = $p2.Y - $p1.Y\n"
        "  $dist = [Math]::Sqrt(($dx * $dx) + ($dy * $dy))\n"
        f"  if ($dist -gt {jitter_px}) {{\n"
        "    Write-Output ('WMU_STATUS:suppressed:cursor_moving:' + [Math]::Round($dist, 1) + 'px')\n"
        "    exit 0\n"
        "  }\n"
        "} catch {}\n"
    )
    return _ps_recent_input_check(idle_seconds) + cursor_sample


def _check_presence_windows(presence_cfg: dict[str, Any]) -> AwakeCheckResult:
    mode = str(presence_cfg.get("mode", "cursor")).lower()
    if mode == "input":
        idle_threshold = max(0.5, float(presence_cfg.get("idle_seconds", 10.0)))
        idle_sec = _win_get_idle_seconds()
        if idle_sec < idle_threshold:
            return AwakeCheckResult(True, "input_active", f"idle={idle_sec:.1f}s < {idle_threshold:.1f}s")
        return AwakeCheckResult(False, "idle", f"idle={idle_sec:.1f}s")

    sample_ms = max(50, min(2000, int(presence_cfg.get("sample_ms", 400))))
    jitter_px = max(0, int(presence_cfg.get("jitter_px", 3)))
    idle_threshold = max(0.5, float(presence_cfg.get("idle_seconds", 10.0)))
    try:
        idle_sec = _win_get_idle_seconds()
    except Exception:
        idle_sec = None
    if idle_sec is not None and idle_sec < idle_threshold:
        return AwakeCheckResult(True, "input_active", f"idle={idle_sec:.1f}s < {idle_threshold:.1f}s")
    p1 = _win_get_cursor_pos()
    time.sleep(sample_ms / 1000.0)
    p2 = _win_get_cursor_pos()
    dist = cursor_delta(p1, p2)
    if dist > jitter_px:
        return AwakeCheckResult(True, "cursor_moving", f"moved {dist:.1f}px > {jitter_px}px")
    return AwakeCheckResult(False, "idle", f"moved {dist:.1f}px <= {jitter_px}px")


def _check_presence_wsl(presence_cfg: dict[str, Any]) -> AwakeCheckResult:
    ps = shutil.which("powershell.exe")
    if not ps:
        return AwakeCheckResult(False, "fail_open", "powershell.exe not found")

    snippet = build_ps_presence_snippet(presence_cfg)
    if not snippet:
        return AwakeCheckResult(False, "disabled", "presence mode is always")

    script = snippet + "Write-Output 'WMU_STATUS:idle'\n"
    proc = subprocess.run(
        [ps, "-NoProfile", "-NonInteractive", "-STA", "-Command", script],
        capture_output=True,
        text=True,
        timeout=8,
        check=False,
    )
    out = (proc.stdout or "").strip()
    if "WMU_STATUS:suppressed:cursor_moving" in out:
        detail = out.split("cursor_moving:", 1)[-1].splitlines()[0]
        return AwakeCheckResult(True, "cursor_moving", detail)
    if "WMU_STATUS:suppressed:input_active" in out:
        return AwakeCheckResult(True, "input_active", "recent keyboard/mouse input")
    if "WMU_STATUS:idle" in out:
        return AwakeCheckResult(False, "idle", "no movement detected")
    return AwakeCheckResult(False, "fail_open", f"unexpected output (rc={proc.returncode})")


def check_user_awake(config: dict[str, Any]) -> AwakeCheckResult:
    """Check whether the user appears awake. Strictly fail-open (returns awake=False on error)."""
    presence_cfg = config.get("presence", {})
    mode = str(presence_cfg.get("mode", "cursor")).lower()
    if mode == "always":
        return AwakeCheckResult(False, "disabled", "presence mode is always")

    try:
        if is_windows():
            return _check_presence_windows(presence_cfg)
        if is_wsl():
            return _check_presence_wsl(presence_cfg)
        return AwakeCheckResult(False, "fail_open", "unsupported environment (Windows/WSL2 only)")
    except Exception as exc:
        return AwakeCheckResult(False, "fail_open", f"presence check error: {exc}")
