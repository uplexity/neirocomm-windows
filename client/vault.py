"""A per-user Windows DPAPI vault. Never write plaintext, even to temp files."""
import ctypes as c
from ctypes import wintypes as w
import json
import os
from pathlib import Path


class Blob(c.Structure):
    _fields_ = [("length", w.DWORD), ("data", c.c_void_p)]


def _crypt(data, decrypt):
    api = c.WinDLL("crypt32", use_last_error=True)
    local_free = c.WinDLL("kernel32", use_last_error=True).LocalFree
    local_free.argtypes = [c.c_void_p]
    local_free.restype = c.c_void_p
    method = api.CryptUnprotectData if decrypt else api.CryptProtectData
    method.argtypes = [c.POINTER(Blob), c.c_void_p, c.c_void_p, c.c_void_p,
                       c.c_void_p, w.DWORD, c.POINTER(Blob)]
    method.restype = w.BOOL
    buffer = c.create_string_buffer(data)
    source = Blob(len(data), c.addressof(buffer))
    target = Blob()
    try:
        # CRYPTPROTECT_UI_FORBIDDEN. No CRYPTPROTECT_LOCAL_MACHINE.
        if not method(c.byref(source), None, None, None, None, 1, c.byref(target)):
            raise c.WinError(c.get_last_error())
        return c.string_at(target.data, target.length)
    finally:
        c.memset(source.data, 0, source.length)
        if target.data:
            c.memset(target.data, 0, target.length)
            local_free(target.data)


class Vault:
    def __init__(self, directory=None):
        folder = directory or Path(os.environ["LOCALAPPDATA"]) / "neirocomm"
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / "device.bin"

    def load(self):
        if not self.path.exists():
            return {}
        return json.loads(_crypt(self.path.read_bytes(), True))

    def save(self, state):
        encrypted = _crypt(json.dumps(state, ensure_ascii=False).encode(), False)
        temp = self.path.with_suffix(".new")
        with temp.open("wb") as file:
            file.write(encrypted)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, self.path)
