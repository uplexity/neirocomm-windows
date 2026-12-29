"""Migrate the installed Windows launcher when a verified app update starts.

The original launcher updates only the versioned client. Keep the shortcut
target stable and replace only known releases, from the signed client itself.
"""
import ctypes
from ctypes import wintypes
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

from app_config import VERSION

BUNDLED = Path(__file__).resolve().parent / "installer" / "neirocommSetup.exe"
PREVIOUS = {
    "84d336acd077c03b2f517567f59fd7a552933b81dba72aa6ca8f9c004cc131b6": "0.5.2",
    # 0.4.5 through 0.5.1 shared a launcher.
    "d264015a46c39bc10c5a80288bea61956ea667ec8dc7f8748072c934dded32ec": "0.5.1",
    "c497e2071c86d7d88385862daf153ec70f1c8c6240293cde185f160ecd448de3": "0.4.0",
    "85d487eca5458c731953d4dc9d8a5d076a7f70279ab7ba234c62765fb1b82849": "0.4.1",
    "60aedc2321a618d5962cdefcb8d8f293598d3f7a407cda16d51444c2190485c0": "0.4.2",
    "8b946b73af569ae8df6f34b5268c6dcd2356efd1e0896ee56b8a6420dfbd0fda": "0.4.3",
    "e6c7ce79775f8795f717394974f9ab6ccafb51981550b6cbe720e95e50b464d9": "0.4.4",
}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def bundled_hash():
    from _neirocomm_build import LAUNCHER_SHA256
    return LAUNCHER_SHA256


def replace_with_backup(target, source, backup):
    # ReplaceFile can rename a running image to a backup on the same volume.
    # A direct overwrite fails if the launcher is waiting for its child.
    replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
    replace.argtypes = [wintypes.LPCWSTR] * 3 + [wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
    replace.restype = wintypes.BOOL
    if not replace(str(target), str(source), str(backup), 0, None, None):
        raise ctypes.WinError(ctypes.get_last_error())


def regular(path):
    attrs = getattr(path.lstat(), "st_file_attributes", 0)
    return not attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT and not path.is_symlink()


def refresh_icons(root):
    # Only notify Explorer about this app. Do not flush the global icon cache.
    shell = ctypes.WinDLL("shell32")
    notify = shell.SHChangeNotify
    notify.argtypes = [wintypes.LONG, wintypes.UINT, wintypes.LPCWSTR, ctypes.c_void_p]
    notify.restype = None
    paths = [root / "neirocomm.exe"]
    folder = ctypes.create_unicode_buffer(260)
    for location in (0x10, 0x02):  # Desktop directory and Start menu Programs
        if shell.SHGetFolderPathW(None, location, None, 0, folder) == 0:
            paths.append(Path(folder.value) / "neirocomm.lnk")
    for path in paths:
        if path.is_file():
            notify(0x2000, 0x0005, str(path), None)  # SHCNE_UPDATEITEM, SHCNF_PATHW


def upgrade(root, client, bundled, expected):
    target = root / "neirocomm.exe"
    if client != root / "versions" / VERSION / "neirocomm.exe":
        return
    manifest = root / "current.txt"
    if not all(regular(p) for p in (root.parent, root, client.parent.parent, client.parent,
                                    client, manifest, target, bundled)):
        return
    old = digest(target)
    if old == expected or old not in PREVIOUS:
        return
    # Only the active release can upgrade the launcher. In particular, a
    # probe of a pending download or a previous release must never change it.
    record = manifest.read_text(encoding="ascii").splitlines()
    if len(record) != 5 or record[:4] != ["neirocomm/windows-x64/v1", VERSION,
                                         str(client.stat().st_size), digest(client)]:
        return
    backup = root / ("neirocomm.launcher." + PREVIOUS[old] + ".bak")
    if os.path.lexists(backup) and (not regular(backup) or digest(backup) != old):
        return
    fd, name = tempfile.mkstemp(dir=root, prefix="launcher-", suffix=".part")
    candidate = Path(name)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(bundled.read_bytes())
            output.flush()
            os.fsync(output.fileno())
        if digest(candidate) != expected or digest(target) != old:
            return
        try:
            replace_with_backup(target, candidate, backup)
            return True
        except OSError:
            # On some filesystems the original may already be at the backup
            # path when the final rename fails. Never leave a broken shortcut.
            if not os.path.lexists(target) and regular(backup) and digest(backup) == old:
                backup.rename(target)
            raise
    finally:
        candidate.unlink(missing_ok=True)


def upgrade_installed():
    if not getattr(sys, "frozen", False):
        return True
    try:
        root = Path(os.environ["LOCALAPPDATA"]) / "neirocomm" / "app"
        if upgrade(root, Path(sys.executable), BUNDLED, bundled_hash()):
            launcher = root / "neirocomm.exe"
            if regular(launcher) and digest(launcher) == bundled_hash():
                # The previous launcher is still supervising this process.
                # Refresh existing links now, without opening another window.
                subprocess.Popen([str(launcher), "--refresh-shortcuts"], cwd=root,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW)
            refresh_icons(root)
        return True
    except (KeyError, OSError, ValueError, ImportError):
        # A transient sharing violation must not prevent access to the app.
        return False
