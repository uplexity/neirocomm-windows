"""Telegram-only proxy. The connection and its credentials never enter the platform client."""
import asyncio
import ipaddress
import re
import socket

from aiohttp import web
from telethon import functions
from telethon.network.connection.tcpfull import ConnectionTcpFull

from local_channels import LocalError


DEFAULT = dict(enabled=False,type="socks5",host="",port=0,username="",password="")


def validate(body, old):
    if not isinstance(body,dict) or set(body)-set(DEFAULT):
        raise LocalError("Проверьте настройки прокси.")
    value = {**DEFAULT, "password":old.get("password",""), **body}
    if (type(value["enabled"]) is not bool or value["type"] not in ("http","socks5") or
            type(value["port"]) is not int or not 0 <= value["port"] <= 65535 or
            not isinstance(value["host"],str) or len(value["host"])>253):
        raise LocalError("Проверьте тип и порт прокси.")
    host = value["host"].strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if host:
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            try:
                host = host.encode("idna").decode("ascii").lower()
            except UnicodeError:
                raise LocalError("Проверьте домен прокси.") from None
            if len(host)>253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",part)
                                      for part in host.split(".")):
                raise LocalError("Укажите IP-адрес или домен без протокола и пути.")
        else:
            if not ip.is_global or "%" in host:
                raise LocalError("Укажите публичный IP-адрес прокси.")
            host = str(ip)
    value["host"] = host
    if value["enabled"] and (not host or not value["port"]):
        raise LocalError("Укажите адрес и порт прокси.")
    for field in ("username","password"):
        text = value[field]
        if (not isinstance(text,str) or any(ord(c)<32 or ord(c)==127 for c in text) or
                len(text.encode("utf8")) > (255 if value["type"]=="socks5" or field=="username" else 1024)):
            raise LocalError("Проверьте логин и пароль прокси.")
    return value


def public(value):
    return {**{k:v for k,v in value.items() if k in DEFAULT and k!="password"},
            "has_password":bool(value.get("password"))}


async def address(host, port):
    items = await asyncio.get_running_loop().getaddrinfo(host,port,type=socket.SOCK_STREAM)
    addresses = [entry[4][0] for entry in items]
    if not addresses or any(not ipaddress.ip_address(addr).is_global for addr in addresses):
        raise OSError("Invalid address")
    return next((addr for addr in addresses if ":" not in addr),addresses[0])


def transport(engine, *, probe=False):
    owner = getattr(engine,"owner",engine)
    value = owner.state.get("proxy",{})
    if not value.get("enabled"):
        return {}
    config = validate(value, {})
    proxy = dict(proxy_type=config["type"],addr=config["host"],port=config["port"],
                 username=config["username"] or None,password=config["password"] or None,rdns=True)

    class ProxyOnly(ConnectionTcpFull):
        def guard(self):
            if (not self._proxy or owner.state.get("proxy") != config or
                    not probe and getattr(owner,"proxy_failed",False)):
                raise OSError("Proxy unavailable")

        async def _connect(self, timeout=None, ssl=None):
            self.guard()
            try:
                async with asyncio.timeout(timeout or 12):
                    addr = await address(config["host"], config["port"])
                    self._proxy = {**self._proxy,"addr":addr}
                    self.guard()
                    return await super()._connect(timeout=timeout,ssl=ssl)
            except Exception:
                if not probe and owner.state.get("proxy")==config:
                    owner.proxy_failed = True
                raise OSError("Proxy unavailable") from None

        def _send(self, data):
            self.guard()
            return super()._send(data)

    return dict(proxy=proxy, connection=ProxyOnly, auto_reconnect=False)


async def manage(req, action, engine, host, headers):
    aid = engine.state["aid"]
    old = engine.state.get("proxy",DEFAULT)
    if action=="/proxy" and req.method=="GET":
        return web.json_response(public(old))
    if action=="/proxy/check" and req.method=="POST":
        if not old.get("enabled"):
            raise LocalError("Сначала включите прокси.")
        async with engine.lock:
            if host.local_account(aid) is not engine or engine.state.get("proxy") != old:
                raise LocalError("Подключение изменилось. Обновите страницу.")
            # Independent empty session, never open the active auth key in a second client.
            client = engine.client("", *await engine.app_credentials(), probe=True)
            try:
                async with asyncio.timeout(20):
                    await client.connect()
                    await client(functions.help.GetConfigRequest())
                return web.json_response(dict(ok=True,message="Соединение с Telegram установлено через прокси."))
            except Exception:
                return web.json_response(dict(ok=False,message="Нет соединения через прокси. Проверьте настройки."))
            finally:
                await client.disconnect()
    if action!="/proxy" or req.method!="PUT":
        raise web.HTTPNotFound()
    value = validate(await req.json(),old)
    async with engine.lock:
        if host.local_account(aid) is not engine or engine.state.get("proxy",DEFAULT) != old:
            raise LocalError("Подключение изменилось. Обновите страницу.")
        if value != old:
            if not engine.sync or not engine.state.get("bound"):
                raise LocalError("Дождитесь подключения компьютера.")
            # Only a reason is sent. Pause and fence outstanding writes before switching sockets.
            await engine.sync.link("transport",reason="changed")
            await engine.stop_relay()
            if engine.tg:
                await engine.tg.disconnect()
            engine.state.update(proxy=value,active=False)
            engine.session_ready = engine.proxy_failed = False
            engine.save()
            engine.tg = engine.client(engine.state["session"],*await engine.app_credentials())
            engine.next_poll = 0
    return web.json_response(public(value))
