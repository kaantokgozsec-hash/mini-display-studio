"""Windows startup manager for Mini Display Studio (Startup folder .lnk + HKCU Run + StartupApproved)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_RUN_PATH = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
APPROVED_STARTUP_PATH = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"
APP_REG_NAME = "MiniDisplayStudio"
STARTUP_LNK_NAME = "Mini Display Studio.lnk"

# Windows Task Manager StartupApproved "Enabled" 12-byte marker
_STARTUP_ENABLED_BYTES = bytes([0x02, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])


def _resolve_pythonw() -> str:
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    if pythonw.exists():
        return str(pythonw)
    return str(exe)


def _startup_folder_lnk() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / STARTUP_LNK_NAME
    return Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / STARTUP_LNK_NAME


def build_startup_command(app_script: Path, *, start_minimized: bool = True) -> str:
    py = _resolve_pythonw()
    flag = " --minimized" if start_minimized else ""
    return f'"{py}" "{app_script.resolve()}"{flag}'


def _is_approved_disabled(approved_path: str, entry_name: str) -> bool:
    """Return True if Task Manager explicitly disabled this startup entry (first byte odd, e.g. 0x03)."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, approved_path, 0, winreg.KEY_READ) as key:
            data, _ = winreg.QueryValueEx(key, entry_name)
            if isinstance(data, (bytes, bytearray)) and len(data) >= 1:
                return (data[0] & 0x01) == 1
    except OSError:
        pass
    return False


def _mark_startup_approved(approved_path: str, entry_name: str, enabled: bool) -> None:
    try:
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, approved_path, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, entry_name, 0, winreg.REG_BINARY, _STARTUP_ENABLED_BYTES)
            else:
                try:
                    winreg.DeleteValue(key, entry_name)
                except FileNotFoundError:
                    pass
    except OSError as exc:
        logger.debug("StartupApproved update warning (%s): %s", approved_path, exc)


def _create_startup_shortcut(app_script: Path, *, start_minimized: bool = True) -> bool:
    """Create a proper Startup-folder .lnk with WorkingDirectory and custom icon."""
    lnk_path = _startup_folder_lnk()
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    py = _resolve_pythonw()
    script_abs = app_script.resolve()
    workdir = script_abs.parent
    ico = workdir / "assets" / "mini_display_studio.ico"
    args = f'"{script_abs}"' + (" --minimized" if start_minimized else "")

    def _ps_quote(s: str) -> str:
        return s.replace("'", "''")

    ps_lines = [
        "$Wsh = New-Object -ComObject WScript.Shell",
        f"$Sc = $Wsh.CreateShortcut('{_ps_quote(str(lnk_path))}')",
        f"$Sc.TargetPath = '{_ps_quote(py)}'",
        f"$Sc.Arguments = '{_ps_quote(args)}'",
        f"$Sc.WorkingDirectory = '{_ps_quote(str(workdir))}'",
        "$Sc.Description = 'Mini Display Studio — 3.5-inch IPS Controller'",
    ]
    if ico.exists():
        ps_lines.append(f"$Sc.IconLocation = '{_ps_quote(str(ico))},0'")
    ps_lines.append("$Sc.Save()")

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "; ".join(ps_lines)],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=creationflags,
        )
        if res.returncode != 0:
            logger.warning("Startup .lnk creation returned %s: %s", res.returncode, res.stderr.strip())
            return False
        return lnk_path.exists()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Startup .lnk creation failed: %s", exc)
        return False


def is_autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False

    lnk = _startup_folder_lnk()
    if lnk.exists() and not _is_approved_disabled(APPROVED_STARTUP_PATH, STARTUP_LNK_NAME):
        return True

    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, APP_REG_NAME)
            if val and not _is_approved_disabled(APPROVED_RUN_PATH, APP_REG_NAME):
                return True
    except (FileNotFoundError, OSError):
        pass
    return False


def set_autostart(enabled: bool, app_script: Path, *, start_minimized: bool = True) -> bool:
    """Enable or disable reliable Windows boot auto-launch (Startup .lnk + HKCU Run)."""
    if sys.platform != "win32":
        return False
    ok_reg = False
    ok_lnk = False
    lnk = _startup_folder_lnk()

    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                cmd = build_startup_command(app_script, start_minimized=start_minimized)
                winreg.SetValueEx(key, APP_REG_NAME, 0, winreg.REG_SZ, cmd)
                _mark_startup_approved(APPROVED_RUN_PATH, APP_REG_NAME, True)
                ok_reg = True
                logger.info("Windows HKCU Run Auto-Launch enabled: %s", cmd)
            else:
                try:
                    winreg.DeleteValue(key, APP_REG_NAME)
                except FileNotFoundError:
                    pass
                _mark_startup_approved(APPROVED_RUN_PATH, APP_REG_NAME, False)
                ok_reg = True
    except OSError as exc:
        logger.error("Failed to update Windows HKCU Run registry key: %s", exc)

    if enabled:
        ok_lnk = _create_startup_shortcut(app_script, start_minimized=start_minimized)
        if ok_lnk:
            _mark_startup_approved(APPROVED_STARTUP_PATH, STARTUP_LNK_NAME, True)
            logger.info("Windows Startup-folder Auto-Launch shortcut created: %s", lnk)
    else:
        try:
            lnk.unlink(missing_ok=True)
            _mark_startup_approved(APPROVED_STARTUP_PATH, STARTUP_LNK_NAME, False)
            ok_lnk = True
            logger.info("Windows Auto-Launch disabled")
        except OSError as exc:
            logger.warning("Could not remove Startup shortcut %s: %s", lnk, exc)

    return ok_reg or ok_lnk
