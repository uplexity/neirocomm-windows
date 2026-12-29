"""Local, per-Windows-user startup. Only the installed launcher can be registered."""
import os
from pathlib import Path
import sys
import winreg

from app_config import VERSION

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "neirocomm"
TRAY = "--startup"  # Also the switch written by older installers.
WINDOW = "--startup-window"


class StartupError(Exception):
    pass


def launcher_path():
    folder = os.environ.get("LOCALAPPDATA")
    if folder:
        root = Path(folder) / "neirocomm" / "app"
        launcher = root / "neirocomm.exe"
        if (root.is_absolute() and launcher.is_file() and
                Path(sys.executable) == root / "versions" / VERSION / "neirocomm.exe"):
            return launcher
    raise StartupError("Автозапуск доступен после установки neirocomm на этот компьютер.")


def _mode(key, launcher):
    try:
        value, kind = winreg.QueryValueEx(key, NAME)
    except FileNotFoundError:
        return None
    if kind == winreg.REG_SZ:
        for mode in (TRAY, WINDOW):
            if value.casefold() == f'"{launcher}" {mode}'.casefold():
                return mode
    # Never overwrite or remove a different program's entry with the same name.
    raise StartupError("В Windows уже есть другая запись автозапуска neirocomm. Проверьте настройки Windows.")


def _state(mode):
    return {"enabled": mode is not None, "in_tray": mode == TRAY}


def preferences(changes=None):
    """Read or update only our Run value. No user-supplied paths or arguments."""
    if changes is not None:
        if (not isinstance(changes, dict) or set(changes) != {"enabled", "in_tray"} or
                any(type(value) is not bool for value in changes.values()) or
                changes["in_tray"] and not changes["enabled"]):
            raise ValueError("Invalid startup settings")
        desired = (TRAY if changes["in_tray"] else WINDOW) if changes["enabled"] else None
    launcher = launcher_path()
    try:
        access = winreg.KEY_QUERY_VALUE
        if changes is not None:
            access |= winreg.KEY_SET_VALUE
        try:
            handle = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, access)
        except FileNotFoundError:
            if changes is None or desired is None:
                return _state(None)
            handle = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, access)
        with handle as key:
            current = _mode(key, launcher)
            if changes is None or desired == current:
                return _state(current)
            if desired is None:
                winreg.DeleteValue(key, NAME)
            else:
                winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, f'"{launcher}" {desired}')
            saved = _mode(key, launcher)
            if saved != desired:
                raise StartupError("Windows не сохранила настройки автозапуска. Попробуйте ещё раз.")
            return _state(saved)
    except OSError as error:
        raise StartupError("Не удалось получить доступ к настройкам автозапуска Windows. Попробуйте ещё раз.") from error
