"""Shared safe file-editing, backup, and hook command helpers."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from wmu.events import is_windows, is_wsl

START_MARKER = "# >>> wmu >>>"
END_MARKER = "# <<< wmu <<<"
WMU_HOOK_SIGNATURE = "wmu hook --agent"
WMU_HOOK_SIGNATURE_RE = re.compile(r"\bwmu(?:\.cli)?\s+hook\s+--agent\b")
WMU_ANTIGRAVITY_KEY = "wmu-notifier"


def backup_file(path: Path) -> Path | None:
    """Create a .wmu.bak copy of path if it exists and return the backup path."""
    if not path.is_file():
        return None
    backup_path = path.with_name(f"{path.name}.wmu.bak")
    try:
        shutil.copy2(path, backup_path)
        return backup_path
    except OSError:
        return None


def has_marked_block(path: Path, start_marker: str = START_MARKER) -> bool:
    if not path.is_file():
        return False
    try:
        return start_marker in path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def upsert_marked_block(
    path: Path,
    block_body: str,
    *,
    start_marker: str = START_MARKER,
    end_marker: str = END_MARKER,
) -> Path | None:
    """Insert or replace a marker-delimited block idempotently in a text file."""
    backup = backup_file(path)
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    new_block = f"{start_marker}\n{block_body.rstrip()}\n{end_marker}\n"

    pattern = re.compile(
        re.escape(start_marker) + r".*?" + re.escape(end_marker) + r"\r?\n?",
        flags=re.DOTALL,
    )
    if pattern.search(existing):
        updated = pattern.sub(new_block, existing, count=1)
    else:
        sep = "" if not existing or existing.endswith("\n\n") else ("\n" if existing.endswith("\n") else "\n\n")
        updated = f"{existing}{sep}{new_block}"

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(updated, encoding="utf-8")
    return backup


def remove_marked_block(
    path: Path,
    *,
    start_marker: str = START_MARKER,
    end_marker: str = END_MARKER,
) -> bool:
    """Remove a marker-delimited block if present. Returns True if modified."""
    if not path.is_file():
        return False
    existing = path.read_text(encoding="utf-8")
    pattern = re.compile(
        r"\r?\n?" + re.escape(start_marker) + r".*?" + re.escape(end_marker) + r"\r?\n?",
        flags=re.DOTALL,
    )
    if not pattern.search(existing):
        return False
    backup_file(path)
    updated = pattern.sub("\n", existing, count=1).lstrip("\n") if existing.startswith(start_marker) else pattern.sub("\n", existing, count=1)
    path.write_text(updated, encoding="utf-8")
    return True


def get_src_dir() -> Path:
    """Return the parent directory containing the wmu package (e.g., <repo>/src)."""
    return Path(__file__).resolve().parent.parent.parent


def get_wmu_posix_command() -> str:
    """Return the command string to invoke wmu inside WSL / Bash / Zsh."""
    found = shutil.which("wmu")
    if found:
        return found
    src_dir = get_src_dir()
    return f'PYTHONPATH="{src_dir}" "{sys.executable}" -m wmu.cli'


def _quote_posix_if_needed(value: str) -> str:
    return f'"{value}"' if any(ch in value for ch in (" ", "\t", "(", ")")) else value


def get_wmu_windows_command() -> str:
    """Return the command string to invoke wmu from Windows-side hooks/shells."""
    if is_windows():
        found = shutil.which("wmu")
        if found:
            return f'"{found}"' if " " in found else found
        exe = f'"{sys.executable}"' if " " in sys.executable else sys.executable
        return f"{exe} -m wmu.cli"

    # Inside WSL2, bridge Windows-hosted IDEs / PowerShell back into this WSL distro.
    distro = os.environ.get("WSL_DISTRO_NAME", "").strip()
    distro_flag = f"-d {distro} " if distro else ""
    found = shutil.which("wmu")
    if found:
        return f"wsl.exe {distro_flag}-- {_quote_posix_if_needed(found)}"
    src_dir = _quote_posix_if_needed(str(get_src_dir()))
    py_exe = _quote_posix_if_needed(sys.executable)
    return f"wsl.exe {distro_flag}-- env PYTHONPATH={src_dir} {py_exe} -m wmu.cli"


def get_windows_user_home_from_wsl() -> Path | None:
    """Best-effort lookup of the Windows user profile directory when running in WSL2."""
    if is_windows():
        return Path.home()
    if not is_wsl():
        return None

    cmd_exe = shutil.which("cmd.exe")
    wslpath = shutil.which("wslpath")
    if cmd_exe and wslpath:
        try:
            proc = subprocess.run(
                [cmd_exe, "/c", "echo", "%USERPROFILE%"],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            win_home = (proc.stdout or "").strip()
            if proc.returncode == 0 and win_home and "%USERPROFILE%" not in win_home:
                conv = subprocess.run(
                    [wslpath, "-u", win_home],
                    capture_output=True,
                    text=True,
                    timeout=4,
                    check=False,
                )
                posix_home = (conv.stdout or "").strip()
                if conv.returncode == 0 and posix_home and Path(posix_home).is_dir():
                    return Path(posix_home)
        except (OSError, subprocess.SubprocessError):
            pass

    users_dir = Path("/mnt/c/Users")
    if users_dir.is_dir():
        linux_user = os.environ.get("USER", "")
        if linux_user:
            for candidate in users_dir.iterdir():
                if candidate.is_dir() and candidate.name.lower() == linux_user.lower():
                    return candidate
    return None
