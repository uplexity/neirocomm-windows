"""Telegram application registration. No user login information or network I/O."""
import json
from pathlib import Path
import re
import sys

VERSION = "0.5.2"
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


def registration():
    if getattr(sys, "frozen", False):
        # Generated only in a private temporary build directory. No external
        # file, environment variable or server response can override this pair.
        from _neirocomm_build import APP_ID, APP_HASH
        return validate(APP_ID, APP_HASH)
    return read_config(LOCAL.read_bytes())
