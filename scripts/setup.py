#!/usr/bin/env python3
"""Install wmu for this machine, then run ``wmu setup``.

From a fresh clone:

    python3 scripts/setup.py

That creates a private environment at ``~/.local/share/wmu/venv`` (system
Python is left alone), detects Cursor, WSL, and Windows Terminal, and asks
what to install. Pass ``--yes`` to install every detected target without a
prompt, or any other ``wmu setup`` flag (``--list``, ``--agent``, ``--shell``,
``--choose``).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def _venv_dir() -> Path:
    data_home = os.environ.get("XDG_DATA_HOME")
    root = Path(data_home) if data_home else Path.home() / ".local" / "share"
    return root / "wmu" / "venv"


def _install_editable(root: Path) -> Path:
    """Install the checkout into a private venv and return that interpreter."""
    venv = _venv_dir()
    python = venv / "bin" / "python"
    if not python.is_file():
        created = subprocess.run([sys.executable, "-m", "venv", str(venv)], check=False)
        if created.returncode != 0:
            raise SystemExit(
                "Could not create a private Python environment. "
                "Install python3-venv, then run this script again."
            )
    installed = subprocess.run(
        [str(python), "-m", "pip", "install", "-q", "-e", str(root)],
        check=False,
        capture_output=True,
        text=True,
    )
    if installed.returncode != 0:
        sys.stderr.write(installed.stderr or installed.stdout or "")
        raise SystemExit(installed.returncode)

    link_dir = Path.home() / ".local" / "bin"
    link_dir.mkdir(parents=True, exist_ok=True)
    link = link_dir / "wmu"
    target = venv / "bin" / "wmu"
    if link.is_symlink() or link.exists():
        if link.is_symlink() and link.resolve() == target.resolve():
            return python
        # Leave an unrelated wmu command in place.
        if not link.is_symlink():
            return python
        link.unlink()
    link.symlink_to(target)
    return python


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    root = Path(__file__).resolve().parent.parent
    python = _install_editable(root)
    completed = subprocess.run([str(python), "-m", "wmu.cli", "setup", *args], check=False)
    return int(completed.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
