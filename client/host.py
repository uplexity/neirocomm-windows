"""Loopback host for the bundled platform. No web content is fetched to run as code."""
import asyncio
import base64
import hashlib
import mimetypes
from pathlib import Path
import re
import secrets
import time
import zipfile

from aiohttp import web
import httpx

from engine import LocalError
from local_accounts import LocalAccounts
from vault import Vault
import startup

API = "https://api.neirocomm.ru"
UI = Path(__file__).with_name("ui.zip")
PROFILE_RESPONSES = {"/auth/me","/auth/login","/auth/verify-email","/auth/password-reset/complete",
                     "/auth/telegram/verify-code","/auth/telegram/complete"}


def problem(detail, status=409):
    return web.json_response({"detail": detail}, status=status)


class Host:
    def __init__(self, vault, choose_file, *, transport=None, ui=UI):
        self.clients = LocalAccounts(vault, self.event)
        self.workers = {}
        self.choose_file = choose_file
        self.credentials = Vault(vault.path.parent / "platform")
        self.http = httpx.AsyncClient(base_url=API, transport=transport, trust_env=False,
                                      follow_redirects=False, timeout=180)
        profile = self.credentials.load()
        session = profile.get("token")
        self.theme = profile.get("theme") if profile.get("theme") in ("dark","light") else ""
        if session:
            self.http.cookies.set("neiro_session", session, domain="api.neirocomm.ru", path="/")
        self.bundle = zipfile.ZipFile(ui)
        html = self.bundle.read("index.html")
        self.index = html.replace(b'<html ',b'<html data-window="connect" ',1).replace(
            b'<head>',b'<head><meta name="neiro-windows" content="1">',1)
        hashes = ["'sha256-" + base64.b64encode(hashlib.sha256(script).digest()).decode() + "'"
                  for script in re.findall(rb"<script>(.*?)</script>", html, re.S)]
        self.policy = ("default-src 'self'; script-src 'self' " + " ".join(hashes) +
            "; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; "
            "media-src 'self' data: blob:; font-src 'self' data:; worker-src 'self' blob:; "
            "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'")
        self.nonce = secrets.token_urlsafe(32)
        self.cookie_name = "neiro_" + secrets.token_hex(8)
        self.cookie = secrets.token_urlsafe(32)
        self.login = None
        self.message = ""
        self.platform_user = None
        self.account_ids = set()
        self.bindings = {}
        self.telegram_ids = {}
        self.epochs = {}
        self.shared = set()
        self.transfer_id = None
        self.selection = profile.get("selection", {})
        self.profile_revision = 0
        self.task = self.timer = None

    @property
    def engine(self):
        return self.clients.current

    def save_profile(self):
        token = next((c.value for c in self.http.cookies.jar if c.name=="neiro_session"),None)
        profile = dict(token=token,theme=self.theme)
        if self.selection:
            profile["selection"] = self.selection
        self.credentials.save(profile)

    def event(self, kind, value):
        if kind == "status":
            self.message = value
        if kind == "qr":
            self.login = dict(id="local", method="qr", status="qr", url=value)
        if kind == "code":
            self.login = dict(id="local", method="phone", status="code")
        if kind == "password":
            method = (self.login or {}).get("method","qr")
            self.login = dict(id="local", method=method, status="password")
        if kind == "expired":
            self.login = dict(id="local", method="qr", status="expired",error=self.message)
        if kind in ("pair", "home", "login"):
            self.login = None

    async def start(self, *, boot=True):
        app = web.Application(client_max_size=52*1024*1024)  # 50 MiB attachments plus multipart framing.
        app.router.add_route("*", "/{tail:.*}", self.dispatch)
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=3)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.address = "127.0.0.1:" + str(self.runner.addresses[0][1])
        self.origin = "http://" + self.address
        if boot:
            # Only existing sessions can start background work. A new account
            # needs a platform login and the explicit Telegram connection flow.
            for engine in self.clients.all:
                if engine.state.get("session"):
                    self.schedule(engine, "boot")
            self.timer = asyncio.create_task(self.background())
        return self.origin + "/open/" + self.nonce

    def schedule(self, engine, command):
        if engine not in self.workers:
            task = asyncio.create_task(engine.run(command))
            self.workers[engine] = task
            task.add_done_callback(lambda _: self.workers.pop(engine, None))

    async def background(self):
        while True:
            await asyncio.sleep(1)
            for engine in self.clients.all:
                if engine.state.get("session") and time.monotonic() >= engine.next_poll:
                    if engine.sync:
                        self.schedule(engine, "tick")
                    elif engine.tg is None and not engine.lock.locked():
                        # The first update can start while the PC is offline.
                        self.schedule(engine, "boot")

    async def close(self):
        await self.runner.cleanup()
        tasks = [t for t in (self.timer, self.task, *self.workers.values()) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.clients.close()
        await self.http.aclose()
        self.bundle.close()

    async def dispatch(self, request):
        h, path = request.headers, request.path
        if (h.get("Host") != self.address or "Authorization" in h or
                h.get("Sec-Fetch-Site", "none") not in ("none", "same-origin") or
                h.get("Origin", self.origin) != self.origin or
                (request.method not in ("GET", "HEAD") and h.get("Origin") != self.origin)):
            raise web.HTTPForbidden()
        common = {"Cache-Control":"no-store", "Referrer-Policy":"no-referrer",
                  "X-Content-Type-Options":"nosniff", "X-Frame-Options":"DENY"}
        if request.method == "GET" and path == "/open/" + self.nonce:
            result = web.HTTPFound("/", headers=common)
            result.set_cookie(self.cookie_name, self.cookie, httponly=True, samesite="Strict")
            raise result
        if not secrets.compare_digest(request.cookies.get(self.cookie_name,"").encode(), self.cookie.encode()):
            raise web.HTTPForbidden()
        if path.startswith("/api/"):
            if (not re.fullmatch(r"/api/[a-zA-Z0-9_./-]+", path) or ".." in path or "//" in path
                    or request.raw_path.split("?")[0] != path):
                raise web.HTTPBadRequest()
            common["Content-Security-Policy"] = "default-src 'none'; sandbox"
            try:
                result = await self.api(request, path[4:], common)
            except web.HTTPRequestEntityTooLarge:
                result = problem("Слишком большой размер запроса.",413)
            except LocalError as exc:
                result = problem(str(exc))
            except httpx.HTTPStatusError as exc:
                result = problem("Проверьте привязку аккаунта и подписку.",exc.response.status_code)
            except (ValueError,TypeError,KeyError):
                result = problem("Проверьте данные.",400)
            except Exception:
                result = problem("Не удалось выполнить действие. Проверьте подключение.",502)
            if isinstance(result, web.Response):
                result.headers.update(common)
            return result
        if request.method != "GET":
            raise web.HTTPNotFound()
        if path.startswith("/assets/") and path[1:] in self.bundle.NameToInfo:
            mime = {".js":"text/javascript",".css":"text/css",".woff2":"font/woff2"}
            kind = mime.get(Path(path).suffix) or mimetypes.guess_type(path)[0] or "application/octet-stream"
            return web.Response(body=self.bundle.read(path[1:]), content_type=kind, headers=common)
        if path.startswith(("/assets/", "/open/")):
            raise web.HTTPNotFound()
        common["Content-Security-Policy"] = self.policy
        return web.Response(body=self.index, content_type="text/html", headers=common)

    async def run(self, command, *args, engine=None):
        engine = engine or self.engine
        if not await engine.run(command, *args):
            raise LocalError(engine.last_message or "Операция недоступна.")

    async def cancel_login(self):
        if self.engine.state.get("session"):
            return
        task,self.task = self.task,None
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        if not self.engine.state.get("session"):
            await self.run("reset_login")
            self.message = ""

    async def platform_profile(self, user_id):
        previous = self.platform_user
        if previous != user_id or not user_id:
            self.account_ids.clear()
            self.bindings.clear()
            self.telegram_ids.clear()
            self.epochs.clear()
            self.transfer_id = None
            self.profile_revision += 1
            if previous and not self.engine.state.get("session"):
                await self.cancel_login()
                self.engine.profile_id = None
            self.login = None
            self.message = ""
        self.platform_user = user_id
        # An unfinished 0.4.4 pairing predates per-profile storage. Adopt it
        # once, and keep it private when the platform user changes later.
        if user_id and self.engine.state.get("session") and not self.engine.state.get("bound") and not self.engine.profile_id:
            self.engine.profile_id = user_id
            self.engine.save()

    def local_account(self, aid):
        if aid in self.account_ids and aid in self.bindings:
            return self.clients.for_account(aid, self.platform_user, self.bindings[aid])
        return None

    def remember_mode(self, row):
        aid = row["id"]
        self.telegram_ids[aid] = row.get("telegram_id")
        self.epochs[aid] = row.get("epoch")
        (self.shared.add if row.get("desktop_protocol") == 2 else self.shared.discard)(aid)
        if row.get("telegram_mode", "desktop" if aid.startswith("pc_") else "cloud") == "desktop":
            self.bindings[aid] = row.get("desktop_binding","")
        else:
            self.bindings.pop(aid, None)

    def describe(self, account):
        engine = self.local_account(account["id"])
        if engine:
            # The device may have changed providers since its last poll.
            return {**account, "desktop_local": True, "desktop_provider": engine.state.get("provider", "platform")}
        return account

    def accounts(self, rows):
        self.account_ids = {row["id"] for row in rows}
        self.bindings.clear()
        self.telegram_ids.clear()
        self.epochs.clear()
        for row in rows:
            self.remember_mode(row)
        for aid in self.account_ids:
            engine = self.local_account(aid)
            if engine and not engine.profile_id:
                engine.profile_id = self.platform_user
                engine.save()
        return web.json_response([self.describe(row) for row in rows])

    def session(self):
        state = self.engine.state
        local = self.engine.profile_id == self.platform_user or (
            state.get("bound") and self.local_account(state.get("aid")) is self.engine)
        if not local:
            return web.json_response(dict(connected=False, bound=False, theme=self.theme))
        return web.json_response(dict(connected=bool(state.get("session")), bound=bool(state.get("bound")),
            account_id=state.get("aid",""), pin=state.get("pin",""), link=state.get("link",""), theme=self.theme))

    async def telegram(self, req, path):
        if path not in ("/telegram/pending","/telegram/login","/telegram/login/local"):
            raise web.HTTPNotFound()
        if self.engine.state.get("session"):
            return web.json_response(dict(id="local",method="qr",status="connected",account_id="local"))
        if req.method == "DELETE":
            await self.cancel_login()
            return web.json_response({})
        if req.method == "POST" and path.endswith("/local"):
            if not self.login or self.login["status"] != "password":
                return problem("Запросите QR-код ещё раз.")
            await self.run("password", (await req.json())["password"])
            return web.json_response(dict(status="connected",account_id="local"))
        if req.method == "POST" and path == "/telegram/login":
            if (not self.login or self.login["status"]=="expired") and (not self.task or self.task.done()):
                self.login = None
                self.message = ""
                self.task = asyncio.create_task(self.engine.run("login"))
        if self.login:
            return web.json_response(self.login)
        # A slow connection is still a live login. Do not stop the QR poll.
        if self.task and not self.task.done():
            return web.json_response(dict(id="local",method="qr",status="connecting"))
        if not self.task:
            return web.json_response(None)
        return web.json_response(dict(id="local",method="qr",status="error",
                                      error=self.message or "Не удалось подключиться к Telegram."))

    async def integration(self, req, path, engine):
        state = engine.state
        if path == "/integrations" and req.method == "GET":
            provider = state["provider"]
            return web.json_response(dict(openai=bool(state.get("api_key")),platform_openai=True,
                                     provider=None if provider=="platform" else provider))
        if path == "/integrations" and req.method == "PUT":
            data = await req.json()
            if not isinstance(data,dict) or set(data) != {"openai_key"} or not isinstance(data["openai_key"],str):
                return problem("Проверьте API-ключ.",400)
            key = data["openai_key"].strip()
            if not re.fullmatch(r"[!-~]{10,500}",key):
                return problem("Проверьте API-ключ.",400)
            await self.run("provider","openai","",key,engine=engine)
            return web.json_response(dict(openai=True,platform_openai=True,provider="openai"))
        if path == "/integrations/openai" and req.method == "DELETE":
            if state.get("provider")=="openai":
                await self.run("provider","platform","",engine=engine)
            return web.json_response({})
        if path == "/integrations/test" and req.method == "POST":
            from local_ai import execute
            if state.get("provider") != "openai":
                return problem("Сначала подключите OpenAI на этом компьютере.")
            try:
                await execute(engine,"ai_ready",{"provider":"openai"},None)
            except Exception:
                return problem("Не удалось проверить ключ. Проверьте доступ к OpenAI с этого ПК.")
            return web.json_response({"ok":True})
        saved = state.setdefault("programs",{})
        if state.get("provider") in ("codex","claude") and state.get("binary"):
            saved[state["provider"]] = state["binary"]
        if path == "/integrations/switch" and req.method=="POST":
            body = await req.json()
            if (not isinstance(body,dict) or set(body)!={"current","provider"} or
                    body["current"]!=state.get("provider")):
                return problem("Обновите настройки ИИ.")
            choice = body["provider"]
            if choice != "platform" and (choice not in ("codex","claude") or choice not in saved):
                return problem("Сначала выберите программу на этом ПК.")
            await self.run("provider",choice,saved.get(choice,""),engine=engine)
            return web.json_response({})
        m = re.fullmatch(r"/integrations/(codex|claude)(?:/(login|logout|models))?", path)
        if not m:
            return problem("В приложении доступны локальные Codex и Claude Code.")
        name, op = m.groups()
        if op == "models" and req.method == "GET":
            return web.json_response([])
        if op == "login" and req.method == "POST":
            binary = await self.choose_file(name)
            if not binary or not Path(binary).is_absolute() or not Path(binary).is_file() or (
                    Path(binary).name.lower() != name+".exe"):
                return problem("Выберите "+name+".exe после входа в CLI на компьютере.")
            if self.local_account(state.get("aid")) is not engine:
                return problem("Войдите в связанный профиль.",403)
            await self.run("provider",name,binary,engine=engine)
        elif op == "logout" and req.method == "POST":
            active = state["provider"] == name
            if "active" in req.query and req.query["active"] != str(active).lower():
                return problem("Подключение изменилось. Обновите настройки.")
            if active:
                await self.run("provider","platform","",engine=engine)
            saved.pop(name,None)
            engine.save()
        elif op or req.method != "GET":
            raise web.HTTPNotFound()
        return web.json_response(dict(installed=True,connected=name in saved,login=None))

    async def windows(self, req, path):
        if not self.platform_user:
            return problem("Сначала войдите в профиль neirocomm.",401)
        profile = str(self.platform_user)
        if path == "/windows/startup":
            if req.method not in ("GET", "PUT"):
                return problem("Метод недоступен.", 405)
            changes = None
            if req.method == "PUT":
                changes = await req.json()
                if changes is None:
                    return problem("Проверьте настройки автозапуска.", 400)
            try:
                return web.json_response(startup.preferences(changes))
            except startup.StartupError as exc:
                return problem(str(exc))
        if path == "/windows/preferences" and req.method == "GET":
            return web.json_response(dict(theme=self.theme, selected=self.selection.get(profile,"")))
        if path == "/windows/selection" and req.method == "POST":
            aid = (await req.json())["id"]
            if aid not in self.account_ids:
                return problem("Выберите аккаунт в этом профиле.",403)
            if self.selection.get(profile) != aid:
                self.selection[profile] = aid
                self.save_profile()
            return web.json_response({})
        if path == "/windows/theme" and req.method == "POST":
            data = await req.json()
            if not isinstance(data,dict) or data.get("theme") not in ("dark","light"):
                return problem("Выберите тему оформления.",400)
            self.theme = data["theme"]
            self.save_profile()
            return web.json_response({})
        if path == "/windows/add" and req.method == "POST":
            data = await req.json() if req.can_read_body else {}
            if (not isinstance(data,dict) or len(data)>1 or set(data)-{"transfer_id","reserve_id"}
                    or not all(isinstance(value,str) and value for value in data.values())):
                return problem("Проверьте выбранный аккаунт.", 400)
            transfer = data.get("transfer_id")
            reserve = data.get("reserve_id")
            if reserve:
                owner = self.local_account(reserve)
                if not owner or not owner.relay or reserve not in self.shared:
                    return problem("Откройте приложение на компьютере c основным Telegram.")
            if transfer and (transfer not in self.account_ids or not self.telegram_ids.get(transfer)
                             or self.local_account(transfer)):
                return problem("Подключение изменилось. Обновите список аккаунтов.")
            previous = self.engine
            candidate = self.clients.begin(self.platform_user, transfer=bool(transfer), reserve_for=reserve)
            self.transfer_id = transfer
            candidate.expected_tid = self.telegram_ids.get(transfer)
            if candidate is not previous:
                self.login = self.task = None
                self.message = ""
            return self.session()
        if path == "/windows/session" and req.method == "GET":
            return self.session()
        if self.engine.profile_id not in (None, self.platform_user):
            return problem("Начните подключение Telegram в этом профиле.",403)
        if path in ("/windows/telegram/phone","/windows/telegram/code") and req.method=="POST":
            if self.engine.state.get("bound") or self.engine.state.get("session"):
                return problem("Выберите добавление нового аккаунта Telegram.")
            self.engine.profile_id = self.platform_user
            key=path.rsplit("/",1)[1]
            body=await req.json()
            if not isinstance(body,dict) or set(body)!={key} or not isinstance(body[key],str):
                return problem("Проверьте введённые данные.",400)
            if key=="phone":
                if self.login or self.task and not self.task.done():
                    return problem("Завершите текущий вход в Telegram.")
                await self.run("login",body[key])
            else:
                if (self.login or {}).get("status")!="code":
                    return problem("Запросите код ещё раз.")
                await self.run("phone_code",body[key].strip())
            if self.engine.state.get("session"):
                return web.json_response(dict(status="connected",account_id="local"))
            return web.json_response(self.login)
        if path.startswith("/telegram"):
            if self.engine.state.get("bound"):
                return problem("Выберите добавление нового аккаунта Telegram.",409)
            self.engine.profile_id = self.platform_user
            return await self.telegram(req,path)
        if path in ("/windows/reserve/code","/windows/reserve/confirm") and req.method == "POST":
            data = await req.json()
            confirming = path.endswith("/confirm")
            candidate = self.engine
            aid = candidate.reserve_for
            owner = self.local_account(aid)
            if (not aid or not owner or owner is candidate or not owner.relay or not isinstance(data,dict)
                    or data.get("id") != aid or set(data) != ({"id","pin"} if confirming else {"id"})
                    or not candidate.state.get("session") or candidate.state.get("bound")
                    or candidate.profile_id != self.platform_user):
                return problem("Проверьте профиль и выбранный резерв.",403)
            async with candidate.lock, owner.lock:
                if candidate is not self.engine or self.local_account(aid) is not owner or not owner.relay:
                    return problem("Профиль изменился.",409)
                if not confirming:
                    return web.json_response(await owner.relay.link("reserve-code"))
                await owner.attach_reserve(candidate, data["pin"])
                if self.local_account(aid) is not owner:
                    return problem("Обновите список аккаунтов.",409)
                self.clients.current = owner
            return self.session()
        if path == "/windows/pair" and req.method == "POST":
            await self.run("pair", (await req.json())["code"])
            return self.session()
        if path == "/windows/refresh" and req.method == "POST":
            if not self.engine.state.get("bound"):
                async with self.engine.lock:
                    await self.engine.tick()
            return self.session()
        if path == "/windows/pending" and req.method == "DELETE":
            if self.engine.state.get("bound") or not self.engine.state.get("session"):
                return problem("Обновите список аккаунтов.")
            await self.run("discard_pending")
            self.task = None
            return web.json_response({})
        raise web.HTTPNotFound()

    async def local_action(self, req, aid, action, engine, headers):
        # Workspaces use the same routes as the browser. Only credential handling is local.
        if action.startswith("/proxy"):
            from local_proxy import manage
            return await manage(req, action, engine, self, headers)
        return None

    async def assistant_events(self, req, source, revision, common):
        # Do not buffer SSE. The web cabinet emits progress, text and keepalives
        # while an assistant is working. Never forward remote cookies to WebView.
        output = web.StreamResponse(status=source.status_code,
            headers={**common, "Content-Type": "text/event-stream; charset=utf-8"})
        await output.prepare(req)
        try:
            async for chunk in source.aiter_bytes():
                if revision != self.profile_revision:
                    break
                await output.write(chunk)
        except (httpx.HTTPError, ConnectionError):
            # Without a final 'done' the normal UI offers a retry. Never replay a POST.
            pass
        try:
            await output.write_eof()
        except ConnectionError:
            pass
        return output

    async def api(self, req, path, common):
        if path.startswith(("/windows","/telegram")):
            return await self.windows(req,path)
        if path.startswith("/admin"):
            raise web.HTTPNotFound()
        if path.startswith("/integrations"):
            engine = self.local_account(req.headers.get("X-Neiro-Account"))
            if not engine:
                return problem("Выберите Telegram, подключённый на этом компьютере.",403)
            return await self.integration(req,path,engine)
        if path in ("/accounts/simulation","/welcome/start") or (path=="/accounts" and req.method!="GET"):
            return problem("В приложении можно добавить только Telegram на этом компьютере.",403)
        headers = {k:req.headers[k] for k in ("Content-Type","X-CSRF-Token","X-Timezone","Accept","Range")
                   if k in req.headers}
        headers["Origin"] = "https://app.neirocomm.ru"
        # Only the authenticated server list determines account ownership.
        # Local sessions never replace, or get used for, a cloud account.
        method = req.method
        if path == "/accounts/connection-check" and method == "POST":
            path,method = "/accounts","GET"
        if path == "/accounts" and not self.platform_user:
            return problem("Сначала войдите в профиль neirocomm.",401)
        if path.startswith("/accounts/"):
            aid = path.split("/")[2]
            if not self.platform_user or aid not in self.account_ids:
                return problem("Откройте профиль, которому принадлежит аккаунт.",403)
            action = path[len("/accounts/")+len(aid):]
            engine = self.local_account(aid)
            if action=="/remove" and method=="POST":
                body = await req.json()
                if not isinstance(body,dict) or body.get("expected_epoch") != self.epochs.get(aid):
                    return problem("Подключение изменилось. Обновите список аккаунтов.")
            if engine:
                result = await self.local_action(req, aid, action, engine, headers)
                if result is not None:
                    return result
            elif aid in self.bindings and action.startswith("/proxy"):
                return problem("Откройте настройки прокси на подключённом компьютере.",403)
            elif aid in self.bindings and aid not in self.shared and ((method=="DELETE" and not action) or
                    (method=="POST" and action in ("/channels","/channel-imports","/start","/pause"))):
                return problem("Действие доступно на компьютере, где подключён этот Telegram.",409)
        if path in ("/desktop/transfer/code","/desktop/transfer/confirm"):
            payload = await req.json()
            confirming = path.endswith("/confirm")
            if (method!="POST" or not self.platform_user or not self.transfer_id or
                    self.engine.profile_id!=self.platform_user or self.engine.state.get("bound") or
                    not self.telegram_ids.get(self.transfer_id) or not self.engine.state.get("session") or
                    self.engine.state.get("tid")!=self.telegram_ids.get(self.transfer_id) or
                    not isinstance(payload,dict) or payload.get("id")!=self.transfer_id or
                    type(payload.get("epoch")) is not int or payload["epoch"]!=self.epochs.get(self.transfer_id) or
                    set(payload)!=({"id","epoch","pin"} if confirming else {"id","epoch"}) or
                    (confirming and (not payload.get("pin") or payload["pin"]!=self.engine.state.get("pin")))):
                return problem("Проверьте выбранный Telegram и повторите подключение.",409)
        elif path.startswith("/desktop/") and path not in ("/desktop/state","/desktop/code","/desktop/action"):
            raise web.HTTPForbidden()
        revision = self.profile_revision
        # Platform requests use only the platform cookie jar. Local cookies,
        # Telegram data and the device bearer token never enter these headers.
        async with self.http.stream(method, "/api"+path, params=list(req.query.items()),
                                    headers=headers, content=None if method!=req.method else await req.read()) as response:
            if (method == "POST" and path.endswith("/stream") and "/assistant/sessions/" in path
                    and response.is_success and revision == self.profile_revision
                    and response.headers.get("Content-Type", "").partition(";")[0].strip().lower() == "text/event-stream"):
                if "set-cookie" in response.headers:
                    self.save_profile()
                return await self.assistant_events(req, response, revision, common)
            await response.aread()
        if self.profile_revision != revision:
            return problem("Профиль изменился. Повторите действие.",409)
        if "set-cookie" in response.headers:
            self.save_profile()
        if (response.is_success and path.startswith("/accounts/") and engine and
                ((method=="DELETE" and not action) or (method=="POST" and action=="/remove"))):
            await self.run("unlink",False,engine=engine)
            if action == "/remove":
                self.account_ids.discard(aid)
        if response.status_code==401 or (path=="/auth/logout" and response.is_success):
            await self.platform_profile(None)
        elif path in PROFILE_RESPONSES and response.is_success:
            profile = response.json()
            user_id = (profile.get("user") or {}).get("id")
            await self.platform_profile(user_id if user_id and profile.get("csrf") else None)
        if path=="/accounts" and method=="GET" and response.is_success:
            return self.accounts(response.json())
        if response.is_success and path.startswith("/accounts/") and action=="/state" and method=="GET":
            data = response.json()
            self.remember_mode(data["account"])
            data["account"] = self.describe(data["account"])
            return web.json_response(data)
        safe = {k:response.headers[k] for k in ("Content-Type","Content-Disposition","Content-Range","Accept-Ranges")
                if k in response.headers}
        return web.Response(status=response.status_code, body=response.content, headers=safe)
