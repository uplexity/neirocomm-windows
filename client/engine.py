"""Telegram authorization, local vault and device lifetime. The VPS owns work queues."""
import asyncio
import re
import secrets
import time
import httpx
from telethon import TelegramClient, errors
from telethon.sessions import StringSession

from app_config import VERSION, registration
from relay import Relay
from sync_api import Sync
from local_channels import ChannelClient, LocalError


class ExpiredLogin(LocalError):
    pass


class Engine(ChannelClient):
    def __init__(self, vault, emit):
        self.vault = vault
        self.emit = emit
        self.state = vault.load()
        self.profile_id = self.state.get("profile_id")
        self.last_message = ""
        self.tg = self.sync = None
        self.lock = asyncio.Lock()
        self.session_ready = False
        self.proxy_failed = False
        self.expected_tid = None
        self.phone_login = None
        self.reserve_for = self.state.get("reserve_for")
        self.next_poll = 0
        self.relay = None
        self.reserves = {}
        self.init_channels()

    def save(self):
        if self.profile_id and self.state.get("session"):
            self.state["profile_id"] = self.profile_id
        self.vault.save(self.state)

    def status(self, text):
        self.last_message = text
        self.emit("status", text)

    def home(self):
        s = self.state
        self.emit("home", (s["tid"], "", s.get("provider","platform"),
                           s.get("active", False), s.get("binary","")))

    async def run(self, command, *args):
        if self.lock.locked() and command == "tick":
            return
        async with self.lock:
            try:
                await getattr(self, command)(*args)
                return True
            except errors.FloodWaitError as exc:
                self.state["wait"] = time.time()+exc.seconds
                self.save()
                self.status("Ограничение Telegram. Пауза на %s с." % exc.seconds)
            except errors.PhoneNumberInvalidError:
                self.status("Проверьте номер телефона и код страны.")
            except errors.PhoneCodeInvalidError:
                self.status("Неверный код Telegram. Повторите ввод.")
            except errors.PhoneCodeExpiredError:
                await self.reset_login()
                self.status("Время ввода кода истекло. Запросите новый код.")
                self.emit("expired",None)
            except errors.PasswordHashInvalidError:
                self.status("Проверьте пароль двухэтапной аутентификации.")
            except errors.ApiIdInvalidError:
                self.status("Telegram отклонил реквизиты приложения. Обратитесь в поддержку.")
            except (errors.UnauthorizedError, errors.AuthKeyError):
                self.session_ready = False
                self.status("Telegram завершил сессию. Отключите компьютер и войдите снова.")
            except ExpiredLogin as exc:
                self.status(str(exc))
                self.emit("expired",None)
            except LocalError as exc:
                self.status(str(exc))
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                if code == 401 and command == "tick" and self.sync:
                    await self.stop_relay()
                    await self.sync.close()
                    self.sync = None
                    self.state = dict(session=self.state["session"], tid=self.state["tid"],
                                      jobs={}, active=False, provider="platform")
                    self.save()
                    if self.tg:
                        await self.tg.disconnect()
                        self.session_ready = False
                self.status({401:"Привязка недействительна. Получите новый код в кабинете.",
                             402:"Проверьте подписку и баланс в кабинете.",
                             403:"Доступ к платформе ограничен.",
                             409:"Действие недоступно. Проверьте привязку и статус в кабинете.",
                             429:"Слишком много попыток. Повторите позже.",
                             503:"Подключение Windows временно недоступно."}.get(code,
                             "Ошибка платформы. Проверьте кабинет."))
            except (OSError, httpx.HTTPError, asyncio.TimeoutError):
                self.status("Нет связи или доступа к хранилищу. Проверьте подключение и перезапустите приложение.")
            except Exception:
                # Telegram, HTTP and CLI exceptions can include secrets. Never print them.
                self.status("Операция не завершена. Проверьте Telegram, настройки и доступ к каналу.")
            finally:
                if command != "tick":
                    self.emit("ready", None)

    def client(self, session, api_id, api_hash, *, probe=False):
        from local_proxy import transport
        return TelegramClient(StringSession(session), api_id, api_hash,
                device_model="neirocomm for Windows", app_version=VERSION,
                flood_sleep_threshold=0, request_retries=0, connection_retries=2,
                raise_last_call_error=True, **transport(self,probe=probe))

    async def boot(self):
        s = self.state
        if not s.get("session"):
            # A new QR is requested by the signed-in Windows client only.
            return
        # Upgrade 0.1 profiles without exporting or replacing their session.
        if "api_hash" in s or "api_id" in s:
            s.pop("api_hash", None)
            s.pop("api_id", None)
            self.save()
        self.next_poll = time.monotonic()+60
        self.tg = self.client(s["session"], *await self.app_credentials())
        if s.get("device"):
            self.sync = Sync(s["device"])
        self.emit("pair", (s.get("pin",""), s.get("link",""))) if not s.get("bound") else self.home()
        await self.tick()

    async def reset_login(self):
        self.phone_login = None
        if self.tg:
            await self.tg.disconnect()
            self.tg = None
        self.emit("login", None)

    @staticmethod
    async def app_credentials():
        try:
            return await asyncio.to_thread(registration)
        except (PermissionError, FileNotFoundError):
            raise LocalError("Проверьте подписку и подтвердите установку neirocomm заново.") from None
        except (OSError, ValueError, ImportError):
            raise LocalError("Не удалось загрузить настройки сборки. Проверьте версию приложения.") from None

    async def login(self, phone=None):
        if self.state.get("session"):
            raise LocalError("Этот компьютер уже подключён.")
        if phone is not None and (not isinstance(phone,str) or not re.fullmatch(r"\+[1-9][0-9]{6,14}",phone)):
            raise LocalError("Введите номер в международном формате.")
        wait = int(self.state.get("wait",0) - time.time())
        if wait>0:
            raise LocalError("Telegram ограничил вход. Повторите через %s с." % (wait+1))
        try:
            self.tg = self.client("", *await self.app_credentials())
            self.status("Подключаюсь к Telegram…")
            try:
                async with asyncio.timeout(55):
                    await self.tg.connect()
                    if phone:
                        sent = await self.tg.send_code_request(phone)
                        if not getattr(sent,"phone_code_hash",None):
                            raise LocalError("Telegram не отправил код. Попробуйте вход по QR-коду.")
                        self.phone_login = (phone,sent.phone_code_hash,time.monotonic()+300)
                        self.emit("code",None)
                        return
                    qr = await self.tg.qr_login()
            except (OSError, asyncio.TimeoutError) as exc:
                raise LocalError("Не удалось связаться с Telegram. Проверьте подключение и повторите попытку.") from exc
            for attempt in range(6):
                self.emit("qr", qr.url)
                try:
                    await qr.wait()
                    break
                except asyncio.TimeoutError:
                    if attempt == 5:
                        raise ExpiredLogin("Время входа истекло. Запросите новый QR-код.") from None
                    await qr.recreate()
            await self.finish()
        except errors.SessionPasswordNeededError:
            self.emit("password", None)
        except BaseException:
            if not self.state.get("session"):
                await self.reset_login()
            raise

    async def phone_code(self, code):
        if not self.phone_login or not self.tg or self.state.get("session"):
            raise LocalError("Запросите код ещё раз.")
        if not isinstance(code,str) or not re.fullmatch("[0-9]{4,10}",code):
            raise LocalError("Проверьте код из Telegram.")
        phone,digest,deadline = self.phone_login
        if time.monotonic()>deadline:
            await self.reset_login()
            raise ExpiredLogin("Время ввода кода истекло. Запросите новый код.")
        try:
            await self.tg.sign_in(phone=phone, code=code, phone_code_hash=digest)
        except errors.SessionPasswordNeededError:
            self.phone_login = None
            self.emit("password",None)
            return
        self.phone_login = None
        await self.finish()

    async def password(self, password):
        await self.tg.sign_in(password=password)
        await self.finish()

    async def finish(self):
        self.phone_login = None
        me = await self.tg.get_me()
        if not me or me.bot:
            raise LocalError("Войдите в личный Telegram.")
        if self.expected_tid and me.id != self.expected_tid:
            # Only the new, unbound QR authorization may be discarded here.
            try:
                async with asyncio.timeout(5):
                    await self.tg.log_out()
            except Exception:
                pass
            finally:
                await self.reset_login()
            raise ExpiredLogin("Вы вошли в другой Telegram. Прежнее подключение сохранено. Войдите в выбранный аккаунт.")
        self.state = dict(session=self.tg.session.save(), tid=me.id, jobs={}, channels={},
                          active=False, provider="platform")
        if self.reserve_for:
            self.state["reserve_for"] = self.reserve_for
        self.save()
        self.session_ready = True
        self.emit("pair", ("",""))

    async def pair(self, code):
        raw = re.sub(r"[\s-]", "", code.lower())
        if not re.fullmatch("[a-f0-9]{20}",raw):
            raise LocalError("Скопируйте 20 символов из кабинета.")
        s = self.state
        if s.get("bound") or not s.get("session"):
            raise LocalError("Проверьте подключение.")
        key, challenge = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        pin = "%06d" % secrets.randbelow(1000000)
        sync = Sync(key)
        try:
            result = await sync.pair(raw, s["tid"], challenge, pin)
            bot = result["bot"]
            if not re.fullmatch("[A-Za-z0-9_]{5,32}",bot):
                raise LocalError("Проверьте адрес бота.")
        except BaseException:
            await sync.close()
            raise
        if self.sync:
            await self.sync.close()
        self.sync = sync
        link = "https://t.me/"+bot+"?start=device_"+challenge
        s.update(device=key, link=link, pin=pin)
        self.save()
        self.emit("pair", (pin, link))

    async def online(self):
        if not self.tg.is_connected():
            await self.tg.connect()
            self.session_ready = False
        if not self.session_ready:
            me = await self.tg.get_me()
            if not me or me.id != self.state["tid"]:
                raise LocalError("Нет доступа к этой сессии Telegram. Выполните вход повторно.")
            self.session_ready = True

    async def provider(self, provider, binary="", api_key=""):
        if provider not in ("codex", "claude", "platform", "openai"):
            raise LocalError("Проверьте настройки ИИ.")
        if not self.relay or not self.state.get("bound"):
            raise LocalError("Дождитесь подключения компьютера.")
        if provider in ("claude","codex") and not binary or provider=="openai" and not api_key:
            raise LocalError("Подключите ваш ИИ на этом компьютере.")
        await self.relay.open(provider)
        if provider in ("codex","claude"):
            self.state.setdefault("programs",{})[provider] = binary
        if provider != self.state.get("provider") or api_key or binary:
            self.state.pop("claude_threads",None)
            self.state.pop("ai_objects",None)
        self.state.update(provider=provider, binary=binary, api_key=api_key)
        self.save()

    async def tick(self):
        s = self.state
        self.next_poll = time.monotonic()+10
        if not self.sync or self.reserve_for:
            return
        if self.proxy_failed:
            await self.sync.link("transport",reason="unavailable")
            await self.stop_relay()
            if self.tg:
                await self.tg.disconnect()
            s["active"] = False
            self.save()
            self.proxy_failed = self.session_ready = False
            self.tg = self.client(s["session"],*await self.app_credentials())
            self.next_poll = time.monotonic()+30
            return
        if self.relay and self.relay.poller and not self.relay.poller.done():
            return
        if s.get("receipt"):
            try:
                await self.sync.receipt(**s["receipt"])
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 409:
                    raise
            s.pop("receipt")
            self.save()
        if self.relay:
            await self.stop_relay()
        self.relay = Relay(self)
        if await self.relay.open():
            self.home()
        else:
            self.next_poll = time.monotonic()+3

    async def stop_relay(self):
        if self.relay:
            await self.relay.stop()
            self.relay = None
        for client in list(self.reserves.values()):
            if client.tg:
                await client.tg.disconnect()
        self.reserves.clear()

    async def reserve(self, tid):
        data = self.state.get("reserves", {}).get(str(tid))
        if not data or data["tid"] != tid:
            raise LocalError("Повторно подключите резервный аккаунт на ПК.")
        if tid not in self.reserves:
            owner = self
            class SubVault:
                def load(self):
                    return data

                def save(self, value):
                    owner.state["reserves"][str(tid)] = value
                    owner.save()

            child = Engine(SubVault(), lambda *_:None)
            child.owner = self
            child.tg = child.client(data["session"], *await self.app_credentials())
            self.reserves[tid] = child
        return self.reserves[tid]

    async def reconcile_reserves(self, rows):
        if not isinstance(rows,dict):
            return
        records = self.state.get("reserves", {})
        for key, item in list(records.items()):
            if not item.get("identity_id"):
                if rows.get(key):
                    item["identity_id"] = rows[key]
                    self.save()
                continue
            if rows.get(key) != item["identity_id"]:
                active = self.reserves.pop(item["tid"], None)
                if active and active.tg:
                    await active.tg.disconnect()
                if self.relay:
                    self.relay.operations.pop(item["tid"],None)
                records.pop(key,None)
                self.save()

    async def attach_reserve(self, candidate, pin):
        from telegram_data import user
        if (not self.relay or not self.state.get("bound") or candidate is self or
                candidate.reserve_for != self.state["aid"] or candidate.state.get("bound") or
                not candidate.state.get("session") or not pin or pin != candidate.state.get("pin")):
            raise LocalError("Проверьте подключение и подтверждение в Telegram.")
        await candidate.online()
        me = user(await candidate.identity(force=True))
        tid = me["id"]
        if tid == self.state["tid"] or tid != candidate.state["tid"]:
            raise LocalError("Выберите другой Telegram для резерва.")
        rows = self.state.setdefault("reserves",{})
        key = str(tid)
        if key in rows and rows[key]["session"] != candidate.state["session"]:
            raise LocalError("Этот резерв уже добавлен.")
        # Save the encrypted record first. A dropped HTTP response is reconciled
        # against the authenticated device roster on the next poll.
        if key not in rows:
            rows[key] = dict(tid=tid, session=candidate.state["session"], jobs={},
                             active=False, provider="platform", profile_id=self.profile_id)
            self.save()
        if not rows[key].get("identity_id"):
            try:
                result = await self.relay.link("reserve",telegram_id=tid,name=me["name"],
                                               username=me["username"],pin=pin)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code < 500 and not rows[key].get("identity_id"):
                    rows.pop(key)
                    self.save()
                raise
            rows[key]["identity_id"] = result["id"]
            self.save()
        # Disconnect this temporary client without logging out the copied session.
        if candidate.tg:
            await candidate.tg.disconnect()
            candidate.tg = None
        if candidate.sync:
            await candidate.sync.close()
            candidate.sync = None
        candidate.state = {}
        candidate.profile_id = candidate.reserve_for = None
        candidate.session_ready = False
        candidate.init_channels()
        candidate.save()

    async def discard_pending(self):
        # Called under the engine lock. A confirmation may have arrived while
        # the previous screen was open. Never log out an already linked account.
        if self.state.get("bound") or not self.state.get("session"):
            raise LocalError("Обновите список аккаунтов.")
        if self.sync:
            # This operation is atomic on the server and cannot revoke a
            # binding that won the race with the back button.
            result = await self.sync.cancel_pair()
            if result.get("linked") is not False:
                raise LocalError("Этот аккаунт уже привязан. Обновите список аккаунтов.")
            await self.sync.close()
            self.sync = None
        await self.unlink()

    async def unlink(self, revoke=True):
        await self.stop_relay()
        self.state["active"] = False
        self.save()
        if self.sync:
            try:
                if revoke:
                    await self.sync.revoke()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 401:
                    raise
            await self.sync.close()
            self.sync = None
        if self.tg:
            if not self.tg.is_connected():
                await self.tg.connect()
            if await self.tg.is_user_authorized() and not await self.tg.log_out():
                raise LocalError("Завершите сеанс в Telegram → Устройства и повторите.")
            await self.tg.disconnect()
            self.tg = None
        self.state = {}
        self.init_channels()
        self.profile_id = self.reserve_for = None
        self.save()
        self.session_ready = False
        self.emit("login", None)
