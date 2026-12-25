"""Shell hook generators and installers for Windows & WSL2 (Bash, Zsh, PowerShell, Clink)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from wmu.events import is_windows
from wmu.integrations.agents import IntegrationResult, IntegrationStatus
from wmu.integrations.common import (
    backup_file,
    get_windows_user_home_from_wsl,
    get_wmu_posix_command,
    get_wmu_windows_command,
    has_marked_block,
    remove_marked_block,
    upsert_marked_block,
)

SHELL_NAMES = ("bash", "zsh", "powershell", "clink")


def _bash_block(cmd: str) -> str:
    return f"""_wmu_cmd=""
_wmu_start=0
_wmu_in_prompt=0

_wmu_preexec() {{
  if [[ -n "$BASH_COMMAND" && "$_wmu_in_prompt" -eq 0 && "$BASH_COMMAND" != "$PROMPT_COMMAND" && "$BASH_COMMAND" != _wmu_precmd* ]]; then
    if [[ -z "$_wmu_cmd" ]]; then
      _wmu_cmd="$BASH_COMMAND"
      _wmu_start=$SECONDS
    fi
  fi
}}

_wmu_precmd() {{
  local _wmu_rc=$?
  _wmu_in_prompt=1
  if [[ -n "$_wmu_cmd" ]]; then
    local _wmu_dur=$(( SECONDS - _wmu_start ))
    local _wmu_last="$_wmu_cmd"
    _wmu_cmd=""
    if (( _wmu_dur >= 2 )); then
      local _wmu_ev="cmd_done"
      if (( _wmu_rc != 0 )); then _wmu_ev="cmd_failed"; fi
      {cmd} notify --event "$_wmu_ev" --duration "$_wmu_dur" --exit-code "$_wmu_rc" --command "$_wmu_last" --from-shell-hook --source bash >/dev/null 2>&1
    fi
  fi
  _wmu_in_prompt=0
}}

trap '_wmu_preexec' DEBUG
case ";${{PROMPT_COMMAND:-}};" in
  *";_wmu_precmd;"*) ;;
  *) PROMPT_COMMAND="_wmu_precmd${{PROMPT_COMMAND:+;$PROMPT_COMMAND}}" ;;
esac"""


def _zsh_block(cmd: str) -> str:
    return f"""autoload -Uz add-zsh-hook
_wmu_cmd=""
_wmu_start=0

_wmu_preexec() {{
  _wmu_cmd="$1"
  _wmu_start=$SECONDS
}}

_wmu_precmd() {{
  local _wmu_rc=$?
  if [[ -n "$_wmu_cmd" ]]; then
    local _wmu_dur=$(( SECONDS - _wmu_start ))
    local _wmu_last="$_wmu_cmd"
    _wmu_cmd=""
    if (( _wmu_dur >= 2 )); then
      local _wmu_ev="cmd_done"
      if (( _wmu_rc != 0 )); then _wmu_ev="cmd_failed"; fi
      {cmd} notify --event "$_wmu_ev" --duration "$_wmu_dur" --exit-code "$_wmu_rc" --command "$_wmu_last" --from-shell-hook --source zsh >/dev/null 2>&1
    fi
  fi
}}

add-zsh-hook preexec _wmu_preexec
add-zsh-hook precmd _wmu_precmd"""


def _powershell_block(cmd: str) -> str:
    return f"""if (-not $global:_wmuOrigPrompt) {{
  $global:_wmuOrigPrompt = (Get-Item function:prompt -ErrorAction SilentlyContinue).ScriptBlock
  $global:_wmuLastId = -1
}}
function global:prompt {{
  $wmuOk = $?
  $wmuRc = if ($wmuOk) {{ 0 }} else {{ 1 }}
  try {{
    $last = Get-History -Count 1 -ErrorAction SilentlyContinue
    if ($last -and $last.Id -ne $global:_wmuLastId) {{
      $global:_wmuLastId = $last.Id
      $dur = [math]::Round(($last.EndExecutionTime - $last.StartExecutionTime).TotalSeconds, 2)
      if ($dur -ge 2) {{
        $ev = if ($wmuRc -eq 0) {{ 'cmd_done' }} else {{ 'cmd_failed' }}
        {cmd} notify --event $ev --duration $dur --exit-code $wmuRc --command $last.CommandLine --from-shell-hook --source powershell | Out-Null
      }}
    }}
  }} catch {{}}
  if ($global:_wmuOrigPrompt) {{
    & $global:_wmuOrigPrompt
  }} else {{
    "PS $($executionContext.SessionState.Path.CurrentLocation)> "
  }}
}}"""


def _clink_lua_content(cmd: str) -> str:
    escaped = cmd.replace("\\", "\\\\").replace('"', '\\"')
    return f"""-- wmu automatic command-duration hook for cmd.exe via Clink
local wmu_start = nil
local wmu_cmd = nil

clink.onbeginedit(function()
  if wmu_start and wmu_cmd then
    local dur = os.time() - wmu_start
    if dur >= 2 then
      local safe_cmd = wmu_cmd:gsub('"', "'")
      local run = '{escaped} notify --event cmd_done --duration ' .. tostring(dur) .. ' --command "' .. safe_cmd .. '" --from-shell-hook --source cmd_clink'
      os.execute(run)
    end
  end
  wmu_start = nil
  wmu_cmd = nil
end)

clink.onendedit(function(line)
  if line and line:match("%S") then
    wmu_cmd = line
    wmu_start = os.time()
  end
end)
"""


def _home_for_shell() -> Path:
    override = os.environ.get("WMU_TEST_HOME")
    return Path(override) if override else Path.home()


def _powershell_profile_path() -> Path | None:
    override = os.environ.get("WMU_TEST_HOME")
    if override:
        return Path(override) / "Documents" / "WindowsPowerShell" / "Microsoft.PowerShell_profile.ps1"
    win_home = get_windows_user_home_from_wsl()
    if not win_home:
        return None
    ps7 = win_home / "Documents" / "PowerShell" / "Microsoft.PowerShell_profile.ps1"
    ps5 = win_home / "Documents" / "WindowsPowerShell" / "Microsoft.PowerShell_profile.ps1"
    if ps7.is_file() or ps7.parent.is_dir():
        return ps7
    return ps5


def _clink_script_path() -> Path | None:
    override = os.environ.get("WMU_TEST_HOME")
    if override:
        return Path(override) / "AppData" / "Local" / "clink" / "wmu.lua"
    win_home = get_windows_user_home_from_wsl()
    if not win_home:
        return None
    return win_home / "AppData" / "Local" / "clink" / "wmu.lua"


def get_shell_statuses() -> list[IntegrationStatus]:
    home = _home_for_shell()
    statuses: list[IntegrationStatus] = []

    bashrc = home / ".bashrc"
    statuses.append(
        IntegrationStatus(
            "shell",
            "bash",
            "Bash",
            bashrc,
            detected=(not is_windows() and shutil.which("bash") is not None) or bashrc.is_file(),
            installed=has_marked_block(bashrc),
        )
    )

    zshrc = home / ".zshrc"
    statuses.append(
        IntegrationStatus(
            "shell",
            "zsh",
            "Zsh",
            zshrc,
            detected=shutil.which("zsh") is not None or zshrc.is_file(),
            installed=has_marked_block(zshrc),
        )
    )

    ps_path = _powershell_profile_path()
    if ps_path is not None:
        statuses.append(
            IntegrationStatus(
                "shell",
                "powershell",
                "PowerShell",
                ps_path,
                detected=ps_path.is_file() or ps_path.parent.is_dir() or shutil.which("powershell.exe") is not None,
                installed=has_marked_block(ps_path),
            )
        )

    clink_path = _clink_script_path()
    if clink_path is not None:
        statuses.append(
            IntegrationStatus(
                "shell",
                "clink",
                "CMD (Clink Lua hook)",
                clink_path,
                detected=clink_path.parent.is_dir(),
                installed=clink_path.is_file(),
                note="plain cmd.exe can always use `wmu run <cmd>`",
            )
        )

    return statuses


def install_shell(name: str) -> IntegrationResult:
    home = _home_for_shell()
    if name == "bash":
        path = home / ".bashrc"
        backup = upsert_marked_block(path, _bash_block(get_wmu_posix_command()))
        return IntegrationResult("bash", True, "installed", path, backup, "restart bash or run: source ~/.bashrc")

    if name == "zsh":
        path = home / ".zshrc"
        backup = upsert_marked_block(path, _zsh_block(get_wmu_posix_command()))
        return IntegrationResult("zsh", True, "installed", path, backup, "restart zsh or run: source ~/.zshrc")

    if name == "powershell":
        path = _powershell_profile_path()
        if path is None:
            return IntegrationResult("powershell", False, "skipped", None, None, "Windows user profile not found")
        backup = upsert_marked_block(path, _powershell_block(get_wmu_windows_command()))
        return IntegrationResult("powershell", True, "installed", path, backup, "restart PowerShell to activate")

    if name == "clink":
        path = _clink_script_path()
        if path is None:
            return IntegrationResult("clink", False, "skipped", None, None, "Clink directory not found")
        backup = backup_file(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_clink_lua_content(get_wmu_windows_command()), encoding="utf-8")
        return IntegrationResult("clink", True, "installed", path, backup, "restart cmd.exe with Clink")

    return IntegrationResult(name, False, "error", None, None, f"unknown shell: {name}")


def uninstall_shell(name: str) -> IntegrationResult:
    home = _home_for_shell()
    if name == "bash":
        path = home / ".bashrc"
        changed = remove_marked_block(path)
        return IntegrationResult("bash", True, "uninstalled" if changed else "skipped", path)

    if name == "zsh":
        path = home / ".zshrc"
        changed = remove_marked_block(path)
        return IntegrationResult("zsh", True, "uninstalled" if changed else "skipped", path)

    if name == "powershell":
        path = _powershell_profile_path()
        if path is None:
            return IntegrationResult("powershell", True, "skipped", None)
        changed = remove_marked_block(path)
        return IntegrationResult("powershell", True, "uninstalled" if changed else "skipped", path)

    if name == "clink":
        path = _clink_script_path()
        if path is None or not path.is_file():
            return IntegrationResult("clink", True, "skipped", path)
        backup = backup_file(path)
        path.unlink(missing_ok=True)
        return IntegrationResult("clink", True, "uninstalled", path, backup)

    return IntegrationResult(name, False, "error", None, None, f"unknown shell: {name}")
