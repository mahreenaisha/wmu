# wmu (Wake Me Up)

A lightweight **Python CLI** tool for **Windows and WSL2** that plays customizable notification chimes when:

- An **IDE AI agent** finishes thinking/replying after waiting `>= 10s`
- A long-running **terminal command** (downloads, installs, builds) finishes or fails after `>= 10s`
- **Awake-aware suppression:** stays silent automatically if your **cursor is moving** (fail-open if presence detection cannot run)

Zero third-party runtime dependencies — uses only the Python standard library and native Windows audio/cursor APIs (with a single-process WSL2 -> Windows bridge).

## Quickstart

From a fresh clone, one command installs wmu and detects this machine:

```bash
python3 scripts/setup.py
```

It creates a private environment in `~/.local/share/wmu/venv` and links `wmu` into `~/.local/bin`. On a terminal it lists what it found (Cursor, WSL bash, Windows Terminal PowerShell, and any other supported agent or shell) and lets you pick. Press Enter to install the detected ones. `python3 scripts/setup.py --yes` skips the menu and installs everything detected. `python3 scripts/setup.py --list` only prints the detection result.

Restart Cursor and open a new terminal tab after setup. WSL is hooked through `~/.bashrc`. Windows Terminal's PowerShell and Windows PowerShell tabs are hooked through their profiles.

```bash
wmu status
wmu test agent_done
wmu run npm install
```

## Commands

| Command | Description |
| :--- | :--- |
| `wmu notify --event <name> ...` | Evaluate filters and trigger a detached chime |
| `wmu hook --agent <name>` | Handle IDE agent lifecycle hook JSON on stdin (`always exits 0`) |
| `wmu run <cmd...>` | Run any command, measure duration, and chime on finish/failure |
| `wmu test [event]` | Play a chime immediately (`--ignore-presence`, `--sync`) |
| `wmu presence` | Test cursor-movement / idle detection right now |
| `wmu status` | Show runtime environment, settings, sound files, and recent history |
| `wmu mute` / `wmu unmute` | Pause or resume notifications |
| `wmu stop` | Stop an active repeating alarm loop |
| `wmu setup` | Detect this machine and install hooks. In a terminal, pick targets or press Enter for everything detected (`--yes`, `--choose`, `--list`, `--agent`, `--shell`) |
| `wmu uninstall` | Remove `wmu` hooks while preserving unrelated settings |
| `wmu config` | View config path and JSON |

## Roadmap

- **Phase 1 (done):** Core CLI, wait-time tracking, cursor-movement suppression, Windows & WSL2 audio engine, bundled chimes, unit tests
- **Phase 2 (current):** Automatic IDE agent hook setup (`Antigravity`, `Claude Code`, `Cursor`, `Codex`, `Gemini CLI`) & shell hooks (`Bash`, `Zsh`, `PowerShell`, `Clink`/`cmd.exe`)
- **Phase 3:** Local web preferences UI (`wmu ui`) for sound picking/upload and settings
- **Phase 4:** Optional Windows toast notifications & extended IDE coverage
