"""Device protocol, separate from the user-facing web platform session."""
import re
import httpx

ORIGIN = "https://api.neirocomm.ru/api/desktop/"


class PrivateField(ValueError):
    pass


# Only plain JSON from the device protocol is allowed. Check before constructing
# a network request, including nested fields in provider responses.
_PRIVATE_FIELDS = frozenset({
    "session","session_string","stringsession","string_session","session_id","auth_key",
    "access_hash","api_hash","api_id","api_key","access_token","refresh_token",
    "authorization","credentials","cli_session","auth_json","cookie","password",
    "phone","phone_number","phone_code_hash","auth_token","device_key","token",
    "path","binary","executable","command","env","shell","qr","thread_id",
})


def check_outbound(value, private=(), depth=0):
    if depth > 22:
        raise PrivateField("invalid device data")
    if isinstance(value,dict):
        for name,item in value.items():
            if not isinstance(name,str) or name.lower() in _PRIVATE_FIELDS:
                raise PrivateField("private device field")
            check_outbound(name, private, depth+1)
            check_outbound(item, private, depth+1)
    elif isinstance(value,(list,tuple)):
        for item in value:
            check_outbound(item, private, depth+1)
    elif isinstance(value,str):
        if any(secret in value for secret in private):
            raise PrivateField("private device data")
    elif value is not None and type(value) not in (bool,int,float):
        raise PrivateField("unsupported device field")


def protected_values(state):
    for record in (state, *state.get("reserves",{}).values()):
        values = (record.get("session"), record.get("api_key"), record.get("api_hash"),
                  record.get("binary"), (record.get("proxy") or {}).get("password"),
                  *record.get("claude_threads",{}).values())
        # Short passwords can match ordinary text. Password fields are forbidden
        # at any length, regardless of whether the value is in the vault.
        for value in values:
            if isinstance(value,str) and len(value)>=8:
                yield value


class Sync:
    def __init__(self, device_key, *, transport=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", device_key):
            raise ValueError("device key")
        self.http = httpx.AsyncClient(
            base_url=ORIGIN, headers={"Authorization": "Bearer " + device_key},
            follow_redirects=False, trust_env=False, timeout=120, transport=transport)

    async def close(self):
        await self.http.aclose()

    async def _request(self, operation, data):
        check_outbound(data)
        response = await self.http.post(operation, json=data)
        response.raise_for_status()
        return response.json()

    async def pair(self, code, telegram_id, challenge, pin):
        return await self._request("pair", dict(code=code, telegram_id=telegram_id,
                                                challenge=challenge, pin=pin))

    async def link(self, route, **fields):
        if route not in {"open","poll","signal","result","authorize","close","reserve","reserve-code","transport","part"}:
            raise ValueError("unsupported route")
        return await self._request("link/" + route, fields)

    async def receipt(self, job_id, result, message_id=0):
        return await self._request("receipt", dict(id=job_id, result=result, message_id=message_id))

    async def cancel_pair(self):
        return await self._request("pair/cancel", {})

    async def revoke(self):
        return await self._request("revoke", {})
