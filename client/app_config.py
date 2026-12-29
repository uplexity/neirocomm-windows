"""Telegram app registration. The public build never embeds application secrets."""
import json
import os
import tempfile
import threading
from pathlib import Path
import re
import sys

VERSION = "0.5.4"
LOCAL = Path(__file__).resolve().with_name("config.local.json")


def validate(api_id, api_hash):
    if not isinstance(api_id, (int, str)) or not re.fullmatch("[1-9][0-9]{0,9}", str(api_id)):
        raise ValueError("Invalid Telegram API ID")
    if int(api_id) >= 2**31 or not isinstance(api_hash, str) or not re.fullmatch("[0-9a-fA-F]{32}", api_hash):
        raise ValueError("Invalid Telegram application credentials")
    return int(api_id), api_hash


def read_config(raw):
    try:
        data = json.loads(raw)
        if not isinstance(data,dict) or set(data) != {"api_id","api_hash"}:
            raise ValueError()
        return validate(data["api_id"], data["api_hash"])
    except (ValueError, TypeError, UnicodeError):
        raise ValueError("Set api_id and api_hash in config.local.json (see config.example.json)") from None


_lock = threading.Lock()


def installed_registration(root, *, transport=None):
    import httpx
    from vault import _crypt
    target = root / "telegram.bin"
    with _lock:
        try:
            return read_config(_crypt(target.read_bytes(), True))
        except (OSError, ValueError):
            pass
        # Only a confirmed installation can provision the application settings.
        # Never send a Telegram session, platform cookie or login code here.
        grant = _crypt((root / "updates.bin").read_bytes(), True).decode("ascii")
        if not re.fullmatch("[a-f0-9]{64}", grant):
            raise ValueError("Invalid installation")
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=15, transport=transport) as http:
            with http.stream("GET", "https://api.neirocomm.ru/api/desktop/windows/client-config",
                             headers={"Authorization": "Bearer " + grant}) as response:
                if response.status_code in (401, 402, 403):
                    raise PermissionError("Installation needs confirmation")
                response.raise_for_status()
                body = bytearray()
                for part in response.iter_bytes(512):
                    body.extend(part)
                    if len(body)>512:
                        raise ValueError("Oversized registration")
        pair = read_config(bytes(body))
        encrypted = _crypt(bytes(body), False)
        fd, name = tempfile.mkstemp(dir=root, prefix="registration-", suffix=".part")
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(encrypted)
            os.replace(name, target)
        finally:
            Path(name).unlink(missing_ok=True)
        return pair


def registration():
    if not getattr(sys, "frozen", False):
        return read_config(LOCAL.read_bytes())
    from _neirocomm_build import PERSONAL
    if PERSONAL:
        return read_config(Path(sys.executable).with_name("config.local.json").read_bytes())
    return installed_registration(Path(os.environ["LOCALAPPDATA"]) / "neirocomm" / "app")
