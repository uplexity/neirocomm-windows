"""Local Telegram sessions. Account IDs come from the platform, never from filenames."""
import asyncio
import re
import secrets
import stat

from engine import Engine
from vault import Vault


def regular(path):
    return not path.is_symlink() and not (
        getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


class LocalAccounts:
    def __init__(self, primary, event):
        self.folder = primary.path.parent / "accounts"
        self.event = event
        self.all = []
        self.current = self.add(primary)  # 0.4.4 and older keep their original DPAPI vault.
        if self.folder.exists() and regular(self.folder):
            for directory in sorted(self.folder.iterdir()):
                if not re.fullmatch(r"[0-9a-f]{32}", directory.name):
                    continue
                try:
                    path = directory / "device.bin"
                    if directory.is_dir() and regular(directory) and path.is_file() and regular(path):
                        self.add(Vault(directory))
                except (OSError, ValueError, TypeError):
                    # An unreadable vault must not block the remaining profiles or be overwritten.
                    continue

    def add(self, vault):
        def emit(kind, value):
            if self.current is engine:
                self.event(kind, value)
        engine = Engine(vault, emit)
        self.all.append(engine)
        return engine

    def for_account(self, aid, profile, binding_id=""):
        if not profile or not aid or (not binding_id and not aid.startswith("pc_")):
            return None
        return next((e for e in self.all if e.state.get("aid") == aid and
                     e.state.get("binding_id","") == binding_id and
                     e.state.get("bound") and e.state.get("session") and
                     e.profile_id in (None, profile)), None)

    def begin(self, profile, *, transfer=False, reserve_for=None):
        # Prefer a signed-in, unfinished account from this profile. Never
        # replace a bound engine to display a new QR, even when it is paused.
        candidate = None if transfer else next((e for e in self.all if e.state.get("session") and
                          not e.state.get("bound") and e.profile_id == profile and
                          e.state.get("reserve_for") == reserve_for), None)
        if candidate is None:
            candidate = next((e for e in self.all if not e.state.get("session") and
                              e.profile_id in (None, profile)), None)
        if candidate is None:
            self.folder.mkdir(exist_ok=True)
            if not regular(self.folder):
                raise OSError("Invalid account folder")
            directory = self.folder / secrets.token_hex(16)
            directory.mkdir()
            candidate = self.add(Vault(directory))
        candidate.profile_id = profile
        candidate.reserve_for = reserve_for
        self.current = candidate
        return candidate

    @property
    def has_session(self):
        return any(e.state.get("session") for e in self.all)

    async def close(self):
        async def close_client(engine):
            await engine.stop_relay()
            if engine.tg:
                await engine.tg.disconnect()
            if engine.sync:
                await engine.sync.close()
        await asyncio.gather(*(close_client(e) for e in self.all), return_exceptions=True)
