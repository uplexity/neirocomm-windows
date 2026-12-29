"""Offline tests of the actual loopback HTTP surface and simulated platform."""
from pathlib import Path
import asyncio
import tempfile
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import startup
from host import Host
from vault import Vault


class PlatformTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.remote = []
        self.expired = False
        self.profile = "profile"
        self.rows = [{"id":"cloud"},{"id":"pc_this"},{"id":"pc_other"}]

        def reply(request):
            self.remote.append(request)
            self.assertEqual(request.url.host, "api.neirocomm.ru")
            if request.url.path == "/api/accounts":
                return httpx.Response(200,json=self.rows)
            if request.url.path.endswith("/state") and request.url.path.startswith("/api/accounts/"):
                return httpx.Response(200,json={"account":{"id":request.url.path.split('/')[3]}})
            if request.url.path == "/api/auth/me" and self.expired:
                return httpx.Response(401,json={"detail":"Expired"})
            if request.url.path == "/api/auth/logout":
                return httpx.Response(200,json={"ok":True},headers={"set-cookie":"neiro_session=; Max-Age=0; Path=/"})
            if request.url.path in ("/api/auth/login","/api/auth/me","/api/auth/verify-email",
                                     "/api/auth/password-reset/complete","/api/auth/telegram/verify-code",
                                     "/api/auth/telegram/complete"):
                return httpx.Response(200,json={"user":{"id":self.profile},"csrf":"csrf"},
                                      headers={"set-cookie":"neiro_session=fixture; Path=/; Secure"})
            return httpx.Response(200,json={},headers={"set-cookie":"neiro_session=fixture; Path=/; Secure"})

        self.choose = AsyncMock()
        self.host = Host(Vault(self.root),self.choose,transport=httpx.MockTransport(reply))
        url = await self.host.start(boot=False)
        self.addAsyncCleanup(self.host.close)
        self.client = httpx.AsyncClient(base_url=self.host.origin,trust_env=False)
        self.addAsyncCleanup(self.client.aclose)
        self.assertEqual((await self.client.get("/")).status_code,403)
        await self.client.get(url)
        self.client.headers["Origin"] = self.host.origin

    async def sign_in(self):
        self.assertEqual((await self.client.get("/api/auth/me")).status_code,200)
        self.assertEqual(self.host.platform_user,"profile")
        self.assertEqual([r.url.path for r in self.remote],["/api/auth/me"])
        self.remote.clear()


    async def test_startup_is_local_typed_and_reversible(self):
        route = "/api/windows/startup"
        disabled = {"enabled":False,"in_tray":False}
        tray = {"enabled":True,"in_tray":True}
        window = {"enabled":True,"in_tray":False}
        launcher = self.root / "test user" / "neirocomm.exe"
        entry = {}
        def read(key,name):
            if name not in entry:
                raise FileNotFoundError()
            return entry[name]
        def write(key,name,_,kind,value):
            entry[name]=(value,kind)
        registry = MagicMock(REG_SZ=1, KEY_QUERY_VALUE=1, KEY_SET_VALUE=2)
        registry.QueryValueEx.side_effect=read
        registry.SetValueEx.side_effect=write
        registry.DeleteValue.side_effect=lambda key,name:entry.pop(name)
        with patch.object(startup,"winreg",registry), patch.object(startup,"launcher_path",return_value=launcher):
            self.assertEqual((await self.client.get(route)).status_code,401)
            self.assertEqual((await self.client.put(route,json=tray)).status_code,401)
            await self.sign_in()
            for data in (None,[],{},{"enabled":"yes","in_tray":True},{"enabled":False,"in_tray":True},
                         {"enabled":1,"in_tray":0},dict(tray,command="other")):
                self.assertEqual((await self.client.put(route,content="null" if data is None else None,json=data)).status_code,400)
            self.assertEqual((await self.client.post(route,json=tray)).status_code,405)
            self.assertEqual((await self.client.put(route,json=tray,headers={"Origin":"https://example.com"})).status_code,403)
            self.assertFalse(registry.OpenKey.called)
            self.assertEqual((await self.client.get(route)).json(),disabled)
            self.assertFalse(registry.SetValueEx.called)
            for data,option in ((window,"--startup-window"),(tray,"--startup"),(tray,"--startup"),(window,"--startup-window")):
                self.assertEqual((await self.client.put(route,json=data)).json(),data)
                self.assertEqual(entry,{"neirocomm":(f'"{launcher}" {option}',1)})
                self.assertEqual((await self.client.get(route)).json(),data)
            self.assertEqual(registry.SetValueEx.call_count,3)
            for args in registry.OpenKey.call_args_list:
                self.assertEqual(args.args[:2],(registry.HKEY_CURRENT_USER,startup.RUN_KEY))
            self.assertEqual((await self.client.put(route,json=disabled)).json(),disabled)
            self.assertFalse(entry)
            entry["neirocomm"]=("another program",1)
            for data in (disabled,tray):
                self.assertEqual((await self.client.put(route,json=data)).status_code,409)
                self.assertEqual(entry,{"neirocomm":("another program",1)})
            registry.OpenKey.side_effect=PermissionError()
            self.assertEqual((await self.client.put(route,json=window)).status_code,409)
            self.assertFalse(self.remote)

    async def test_assistant_first_delta_precedes_completion_and_stays_in_profile(self):
        await self.sign_in()
        await self.client.get("/api/accounts")
        route = "/api/accounts/pc_this/assistant/sessions/example/messages"
        first = b'event: delta\ndata: {"text":"first"}\n\n'
        final = b'event: done\ndata: {"text":"final"}\n\n'
        proceed, closed = asyncio.Event(), asyncio.Event()
        calls = []

        class Events(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield first
                await asyncio.wait_for(proceed.wait(), 6)
                yield final

            async def aclose(self):
                closed.set()

        def stream(req):
            calls.append(req.url.path)
            return httpx.Response(200, stream=Events(), headers={
                "content-type":"text/event-stream; charset=utf-8",
                "set-cookie":"neiro_session=private; Secure; Path=/"})

        for suffix in ("/stream","/id/continue/stream","/id/decision/stream"):
            proceed.clear()
            closed.clear()
            with patch.object(self.host.http._transport, "handler", stream):
                async with self.client.stream("POST", route+suffix, json={}) as r:
                    self.assertEqual(r.status_code, 200)
                    self.assertNotIn("set-cookie", r.headers)
                    self.assertIn("sandbox", r.headers["content-security-policy"])
                    self.assertEqual(r.headers["cache-control"], "no-store")
                    chunks = r.aiter_bytes()
                    self.assertEqual(await asyncio.wait_for(anext(chunks), 3), first)
                    self.assertFalse(closed.is_set())
                    switch = "decision" in suffix
                    if switch:
                        await self.host.platform_profile(None)
                    proceed.set()
                    self.assertEqual(b"".join([p async for p in chunks]), b"" if switch else final)
                await asyncio.wait_for(closed.wait(), 2)
        self.assertEqual(len(calls),3)

    async def test_support_attachments_fit_the_same_limit_as_online(self):
        await self.sign_in()
        payload = b"0" * (33*1024*1024)
        r = await self.client.post("/api/support/messages",content=payload)
        self.assertEqual(r.status_code,200)
        self.assertEqual(len(self.remote[-1].content),len(payload))

    async def test_phone_code_and_password_stay_on_device(self):
        from types import SimpleNamespace
        from telethon import errors
        from unittest.mock import Mock
        number, code = "+12025550103","42581"
        self.assertEqual((await self.client.post("/api/windows/telegram/phone",json={"phone":number})).status_code,401)
        await self.sign_in()
        e=self.host.engine
        telegram=SimpleNamespace(connect=AsyncMock(),disconnect=AsyncMock(),
             session=SimpleNamespace(save=lambda:"fake-local-session"),
             send_code_request=AsyncMock(return_value=SimpleNamespace(phone_code_hash="only-in-memory")),
             sign_in=AsyncMock(side_effect=[errors.PhoneCodeInvalidError(None),errors.SessionPasswordNeededError(None),True]),
             get_me=AsyncMock(return_value=SimpleNamespace(id=427881,bot=False)),is_connected=lambda:True)
        e.client=Mock(return_value=telegram)
        e.app_credentials=AsyncMock(return_value=(123,"x"*32))
        for value in ("phone", "12025550103",number+"ext"):
            r=await self.client.post("/api/windows/telegram/phone",json={"phone":value})
            self.assertEqual(r.status_code,409)
        telegram.send_code_request.assert_not_called()
        r=await self.client.post("/api/windows/telegram/phone",json={"phone":number})
        self.assertEqual(r.json()["status"],"code")
        self.assertNotIn(number,r.text)
        telegram.send_code_request.assert_awaited_once_with(number)
        self.assertEqual((await self.client.post("/api/windows/telegram/code",json={"code":"00000"})).status_code,409)
        r=await self.client.post("/api/windows/telegram/code",json={"code":code})
        self.assertEqual(r.json()["status"],"password")
        telegram.sign_in.assert_awaited_with(phone=number,code=code,phone_code_hash="only-in-memory")
        self.assertIsNone(e.phone_login)
        r=await self.client.post("/api/telegram/login/local",json={"password":"local-password"})
        self.assertEqual(r.json()["status"],"connected")
        self.assertEqual(e.vault.load()["session"],"fake-local-session")
        self.assertNotIn(number,str(e.vault.load()))
        self.assertNotIn("only-in-memory",str(e.vault.load()))
        self.assertNotIn("local-password",str(e.vault.load()))
        self.assertNotIn(code,str(e.vault.load()))
        self.assertEqual(self.remote,[])

    async def test_first_boot_stays_off_telegram_until_authenticated(self):
        host=Host(Vault(self.root/"fresh"),None,transport=httpx.MockTransport(
            lambda req:httpx.Response(401,json={"detail":"Not signed in"})))
        host.engine.login=AsyncMock()
        url=await host.start()
        self.addAsyncCleanup(host.close)
        async with httpx.AsyncClient(base_url=host.origin,trust_env=False) as client:
            await client.get(url)
            client.headers["Origin"]=host.origin
            self.assertEqual((await client.get("/api/auth/me")).status_code,401)
            for method,path in (("GET","windows/session"),("GET","telegram/pending"),
                                ("POST","telegram/login"),("POST","telegram/login/local"),("POST","windows/pair")):
                result=await client.request(method,"/api/"+path,json={})
                self.assertEqual(result.status_code,401,path)
            self.assertIsNone(host.task)
            host.engine.login.assert_not_called()

    async def test_only_completed_authentication_unlocks_telegram(self):
        for path in ("email","register","telegram/start","password-reset/verify"):
            await self.client.post("/api/auth/"+path,json={})
            self.assertEqual((await self.client.get("/api/telegram/pending")).status_code,401)
        for path in ("login","verify-email","password-reset/complete","telegram/verify-code","telegram/complete"):
            await self.client.post("/api/auth/"+path,json={})
            self.assertEqual((await self.client.get("/api/telegram/pending")).status_code,200)
            await self.client.post("/api/auth/logout")
            self.assertEqual((await self.client.get("/api/telegram/pending")).status_code,401)

    async def test_logout_or_expired_profile_cancels_pending_qr(self):
        active=asyncio.Event()
        async def wait_for_scan():
            self.host.event("qr","tg://login?token=fixture")
            active.set()
            await asyncio.Event().wait()
        self.host.engine.login=wait_for_scan
        for status in ("logout","expired"):
            active.clear()
            await self.client.post("/api/auth/login",json={})
            await self.client.post("/api/telegram/login")
            await asyncio.wait_for(active.wait(),3)
            pending=self.host.task
            if status=="logout":
                await self.client.post("/api/auth/logout")
            else:
                self.expired=True
                self.assertEqual((await self.client.get("/api/auth/me")).status_code,401)
            self.assertTrue(pending.cancelled())
            self.assertIsNone(self.host.login)
            self.assertEqual((await self.client.get("/api/telegram/pending")).status_code,401)

    async def test_local_boundary(self):
        self.assertIn("neiro-windows",(await self.client.get("/")).text)
        for header in ({"Origin":"https://app.neirocomm.ru"}, {"Sec-Fetch-Site":"cross-site"},
                       {"Host":"example.org"}, {"Authorization":"Bearer test"}):
            result = await self.client.get("/api/windows/session",headers=header)
            self.assertEqual(result.status_code,403)
        for path in ("/api/telegram/session","/api/windows/exec","/api/integrations/openai",
                     "/api/desktop/poll","/api/accounts/cloud/start","/api/telegram%2flogin"):
            result = await self.client.post(path,json={})
            self.assertGreaterEqual(result.status_code,400)
        self.assertFalse(self.remote)

    async def test_pending_login_returns_progress_instead_of_a_false_timeout(self):
        await self.sign_in()
        gate=asyncio.Event()
        async def delayed_login():
            self.host.event("status","Подключаюсь к Telegram…")
            await gate.wait()
            self.host.event("qr","tg://login?token=fixture")
        login=AsyncMock(side_effect=delayed_login)
        self.host.engine.login=login
        for method,path in (("POST","login"),("GET","pending"),("GET","login/local"),("POST","login")):
            result=await asyncio.wait_for(self.client.request(method,"/api/telegram/"+path),2)
            self.assertEqual(result.json()["status"],"connecting")
            self.assertNotIn("error",result.json())
        login.assert_awaited_once()
        gate.set()
        await self.host.task
        self.assertEqual((await self.client.get("/api/telegram/pending")).json()["status"],"qr")
        self.assertFalse(self.remote)

    async def test_login_retry_replaces_failed_attempt(self):
        await self.sign_in()
        from engine import LocalError
        async def fail():
            raise LocalError("Временная ошибка")
        self.host.engine.login=fail
        await self.client.post("/api/telegram/login")
        await self.host.task
        failure=(await self.client.get("/api/telegram/pending")).json()
        self.assertEqual((failure["status"],failure["error"]),("error","Временная ошибка"))
        await self.client.delete("/api/telegram/login/local")
        self.assertIsNone((await self.client.get("/api/telegram/pending")).json())
        async def ok():
            self.host.event("qr","tg://login?token=next")
        self.host.engine.login=ok
        await self.client.post("/api/telegram/login")
        await self.host.task
        self.assertEqual((await self.client.get("/api/telegram/pending")).json()["status"],"qr")
        self.assertFalse(self.remote)

    async def test_expired_qr_reopens_with_a_new_code(self):
        await self.sign_in()
        from engine import ExpiredLogin
        async def expired():
            raise ExpiredLogin("Истекло время входа")
        self.host.engine.login=expired
        await self.client.post("/api/telegram/login")
        await self.host.task
        status=(await self.client.get("/api/telegram/pending")).json()
        self.assertEqual(status["status"],"expired")
        self.assertNotIn("url",status)
        async def next_login():
            self.host.event("qr","tg://login?token=refreshed")
        self.host.engine.login=next_login
        await self.client.post("/api/telegram/login")
        await self.host.task
        self.assertEqual((await self.client.get("/api/telegram/pending")).json()["status"],"qr")
        self.assertFalse(self.remote)

    async def test_appearance_local_and_preserves_platform_login(self):
        path="/api/windows/theme"
        self.assertEqual((await self.client.post(path,json={"theme":"dark"})).status_code,401)
        await self.client.get("/api/auth/me")
        await self.client.get("/api/accounts")
        self.assertEqual((await self.client.post(path,json={"theme":"other"})).status_code,400)
        self.assertEqual((await self.client.post(path,json={"theme":"dark"})).status_code,200)
        self.assertEqual(len(self.remote),2)
        self.assertEqual((await self.client.get("/api/windows/session")).json()["theme"],"dark")
        self.assertEqual(self.host.credentials.load(),{"theme":"dark","token":"fixture"})
        again=Host(Vault(self.root),self.choose)
        self.assertEqual(again.theme,"dark")
        await again.http.aclose()
        again.bundle.close()


    async def test_existing_accounts_without_telegram_and_profile_selection(self):
        self.rows=[dict(id="empty",simulation=1,connected=0),dict(id="paused",connected=0),
                   dict(id="cloud",connected=1),dict(id="pc_elsewhere",connected=1)]
        self.host.engine.login=AsyncMock()
        await self.sign_in()
        self.assertEqual((await self.client.get("/api/accounts")).json(),self.rows)
        for row in self.rows:
            page=await self.client.get("/api/accounts/"+row["id"]+"/state")
            self.assertEqual(page.json()["account"]["id"],row["id"])
        await self.client.post("/api/windows/selection",json={"id":"empty"})
        await self.client.post("/api/windows/selection",json={"id":"paused"})
        selected=(await self.client.get("/api/windows/preferences")).json()
        self.assertEqual(selected["selected"],"paused")
        self.assertEqual(self.host.credentials.load()["selection"],{"profile":"paused"})
        before=len(self.remote)
        for path in ("accounts/simulation","welcome/start","accounts","accounts/foreign/start",
                     "accounts/pc_elsewhere/channels","windows/selection","integrations/codex/login"):
            r=await self.client.post("/api/"+path,json={"mode":"simulation","id":"unlisted"})
            self.assertGreaterEqual(r.status_code,400,path)
        self.assertEqual(len(self.remote),before)
        self.host.engine.login.assert_not_awaited()
        self.assertFalse(self.host.clients.has_session)
        self.assertIsNone(self.host.task)
        await self.client.post("/api/auth/logout")
        self.assertEqual((await self.client.get("/api/accounts/empty/state")).status_code,403)
        self.profile="other"
        await self.client.get("/api/auth/me")
        self.assertEqual((await self.client.get("/api/windows/preferences")).json()["selected"],"")
        self.assertEqual((await self.client.get("/api/accounts/empty/state")).status_code,403)

    async def test_add_second_account_isolated_local_vault_and_restart(self):
        await self.sign_in()
        first=self.host.engine
        first.state.update(session="first-private-session",aid="pc_this",tid=101,device="private-first",
                           bound=True,active=False,provider="platform")
        first.save()
        await self.client.get("/api/accounts")
        before=first.vault.path.read_bytes()
        login=await self.client.post("/api/windows/add")
        self.assertFalse(login.json()["connected"])
        second=self.host.engine
        self.assertIsNot(first,second)
        again=await self.client.post("/api/windows/add")
        self.assertIs(second,self.host.engine)
        self.assertFalse(again.json()["connected"])
        second.state.update(session="second-private-session",aid="pc_other",tid=102,device="private-second",
                            bound=True,active=False,provider="platform")
        second.save()
        self.assertEqual(first.vault.path.read_bytes(), before)
        self.assertNotEqual(first.vault.path,second.vault.path)
        for e in (first,second):
            self.assertNotIn(e.state["session"].encode(),e.vault.path.read_bytes())
            self.assertNotIn(e.state["device"].encode(),e.vault.path.read_bytes())
            e.tg, e.sync = AsyncMock(), AsyncMock()
            e.add_channels=AsyncMock(side_effect=AssertionError("VPS owns the channel list"))
        rows=(await self.client.get("/api/accounts")).json()
        self.assertEqual([a["id"] for a in rows if a.get("desktop_local")],["pc_this","pc_other"])
        self.assertTrue((await self.client.get("/api/accounts/pc_other/state")).json()["account"]["desktop_local"])
        self.assertFalse((await self.client.get("/api/accounts/cloud/state")).json()["account"].get("desktop_local"))
        for aid in ("pc_this","pc_other","cloud"):
            result=await self.client.post("/api/accounts/"+aid+"/channels",json={"links":["@"+aid]})
            self.assertEqual(result.status_code,200)
        first.add_channels.assert_not_awaited()
        second.add_channels.assert_not_awaited()
        self.assertEqual([item.url.path for item in self.remote[-3:]],[
            "/api/accounts/pc_this/channels","/api/accounts/pc_other/channels","/api/accounts/cloud/channels"])
        self.assertEqual(self.remote[-1].url.path,"/api/accounts/cloud/channels")
        for request in self.remote:
            self.assertNotIn("X-Neiro-Account",request.headers)
            for secret in ("first-private-session","second-private-session","private-first","private-second"):
                self.assertNotIn(secret,str(request.url)+str(request.headers)+str(request.content))
        restored=Host(Vault(self.root),self.choose)
        self.addAsyncCleanup(restored.http.aclose)
        self.addCleanup(restored.bundle.close)
        self.assertEqual(len(restored.clients.all),2)
        for e in (first,second):
            recovered=restored.clients.for_account(e.state["aid"],"profile")
            self.assertEqual(recovered.state["session"],e.state["session"])
            self.assertIsNone(restored.clients.for_account(e.state["aid"],"other"))
        self.assertEqual((await self.client.delete("/api/windows/pending")).status_code,409)
        second.tg=None
        self.assertEqual((await self.client.delete("/api/accounts/pc_other")).status_code,200)
        self.assertEqual(second.vault.load(),{})
        self.assertEqual(first.vault.path.read_bytes(),before)

    async def test_pending_session_is_not_shared_across_profile_switch(self):
        await self.sign_in()
        await self.client.post("/api/windows/add")
        engine=self.host.engine
        engine.state.update(session="sensitive-session",tid=72,pin="private-pin",link="private-link")
        engine.save()
        await self.client.post("/api/auth/logout")
        self.profile="second"
        await self.client.get("/api/auth/me")
        self.assertNotIn("private",(await self.client.get("/api/windows/session")).text)
        self.assertEqual((await self.client.post("/api/windows/pair",json={"code":"0"*20})).status_code,403)
        self.assertFalse((await self.client.post("/api/windows/add")).json()["connected"])
        self.assertIsNot(self.host.engine,engine)
        await self.client.post("/api/auth/logout")
        self.profile="profile"
        await self.client.get("/api/auth/me")
        self.assertEqual((await self.client.post("/api/windows/add")).json()["pin"],"private-pin")
        self.assertIs(self.host.engine,engine)

    async def test_transfer_pins_local_access_to_current_binding_not_account_prefix(self):
        await self.sign_in()
        self.rows=[dict(id='stable',telegram_mode='cloud',telegram_id=501,epoch=4),
                   dict(id='pc_legacy',telegram_mode='cloud',telegram_id=502)]
        await self.client.get('/api/accounts')
        self.assertEqual((await self.client.post('/api/windows/add',json={'transfer_id':'other'})).status_code,409)
        await self.client.post('/api/windows/add',json={'transfer_id':'stable'})
        engine=self.host.engine
        self.assertEqual(engine.expected_tid,501)
        bad=AsyncMock()
        bad.get_me.return_value.id=999
        bad.get_me.return_value.bot=False
        engine.tg=bad
        await engine.run('finish')
        bad.log_out.assert_awaited_once()
        self.assertFalse(engine.state.get('session'))
        self.assertIn('другой Telegram',self.host.login['error'])
        engine.state.update(tid=501,session='test-local-only',active=False,pin='111111',provider='platform')
        request=dict(id='stable',epoch=4)
        path='/api/desktop/transfer/'
        self.assertEqual((await self.client.post(path+'code',json=dict(request,session='secret'))).status_code,409)
        self.assertEqual((await self.client.post(path+'code',json=request)).status_code,200)
        self.assertEqual((await self.client.post(path+'confirm',json=dict(request,pin='999999'))).status_code,409)
        self.assertEqual((await self.client.post(path+'confirm',json=dict(request,pin='111111'))).status_code,200)
        engine.sync=AsyncMock()
        engine.sync.link.return_value=dict(account_id='stable',binding_id='current',protocol=2,running=False)
        from telethon import types
        engine.tg=AsyncMock()
        engine.online=AsyncMock()
        engine.identity=AsyncMock(return_value=types.User(id=501,first_name="Local"))
        with patch('relay.Relay.listen',new_callable=AsyncMock):
            await engine.tick()
        self.assertEqual(engine.state['binding_id'],'current')
        self.assertIsNone(self.host.local_account('stable'))
        self.rows[0].update(telegram_mode='desktop',desktop_binding='current')
        self.assertTrue((await self.client.get('/api/accounts')).json()[0]['desktop_local'])
        self.assertIs(self.host.local_account('stable'),engine)
        self.assertEqual((await self.client.post('/api/accounts/stable/remove',json={'expected_epoch':3})).status_code,409)
        engine.sync.revoke.assert_not_awaited()
        self.rows[0]['desktop_binding']='different'
        self.assertFalse((await self.client.get('/api/accounts')).json()[0].get('desktop_local'))
        self.assertIsNone(self.host.local_account('stable'))
        self.assertEqual((await self.client.post('/api/accounts/stable/start')).status_code,409)
        self.assertEqual((await self.client.post('/api/accounts/pc_legacy/start')).status_code,200)
        self.assertNotIn('test-local-only',str([r.content for r in self.remote]))
        self.assertNotIn('secret',str([r.content for r in self.remote]))

    async def test_login_and_cli(self):
        await self.sign_in()
        self.host.event("qr","tg://login?token=local-qr")
        self.assertIn("local-qr",(await self.client.get("/api/telegram/pending")).text)
        self.host.event("password",None)
        engine = self.host.engine
        engine.password = AsyncMock()
        await self.client.post("/api/telegram/login/local",json={"password":"secret-2fa"})
        engine.password.assert_awaited_once_with("secret-2fa")
        self.assertFalse(self.remote)
        engine.state.update(session="local-session",device="device-key",aid="pc_this",
                            bound=True,active=False,provider="platform")
        engine.sync = AsyncMock()
        engine.relay = AsyncMock()
        binary = self.root/"codex.exe"
        binary.touch()
        self.choose.return_value = str(binary)
        result = await self.client.get("/api/auth/me")
        self.assertNotIn("set-cookie",result.headers)
        expected=[dict(id="cloud"),dict(id="pc_this",desktop_local=True,desktop_provider="platform"),dict(id="pc_other")]
        self.assertEqual((await self.client.get("/api/accounts")).json(),expected)
        self.assertEqual((await self.client.post("/api/accounts/connection-check")).json(),expected)
        self.assertEqual((await self.client.get("/api/accounts/pc_foreign/state")).status_code,403)
        self.assertEqual((await self.client.post("/api/integrations/codex/login")).status_code,403)
        self.client.headers["X-Neiro-Account"]="pc_other"
        self.assertEqual((await self.client.post("/api/integrations/codex/login")).status_code,403)
        self.client.headers["X-Neiro-Account"]="pc_this"
        self.assertTrue((await self.client.post("/api/integrations/codex/login")).json()["connected"])
        self.choose.assert_awaited_once_with("codex")
        self.assertEqual(engine.state["binary"],str(binary))
        engine.relay.open.assert_awaited_once_with("codex")
        self.assertEqual(self.host.describe({"id":"pc_this"})["desktop_provider"],"codex")
        self.assertEqual(self.host.describe({"id":"pc_other","desktop_provider":"claude"}),
                         {"id":"pc_other","desktop_provider":"claude"})
        self.assertFalse((await self.client.post("/api/integrations/codex/logout")).json()["connected"])
        self.assertEqual(engine.state["provider"],"platform")
        self.assertEqual(len(self.remote),3)
        for req in self.remote:
            message = str(req.url)+str(req.headers)+str(req.content)
            for private in ("local-session","device-key","local-qr","secret-2fa",self.host.cookie,str(binary)):
                self.assertNotIn(private,message)
        self.assertEqual(self.remote[1].headers["Cookie"],"neiro_session=fixture")

    async def bind_local_account(self):
        await self.sign_in()
        self.rows[1].update(desktop_protocol=2,telegram_mode="desktop",desktop_binding="one",telegram_id=551,epoch=1)
        engine = self.host.engine
        engine.state.update(tid=551,session="test-only-local-session",aid="pc_this",binding_id="one",
                            bound=True,active=False,provider="platform",jobs={})
        engine.tg, engine.sync, engine.relay = AsyncMock(), AsyncMock(), AsyncMock()
        engine.relay.operations = {}
        engine.save()
        await self.client.get("/api/accounts")
        self.remote.clear()
        return engine

    async def test_openai_and_proxy_stay_inside_the_selected_vault(self):
        engine = await self.bind_local_account()
        key="sk-test-local-secret-98765"
        self.client.headers["X-Neiro-Account"]="pc_this"
        url="/api/integrations"
        saved=await self.client.put(url,json={"openai_key":key})
        self.assertEqual(saved.status_code,200)
        self.assertNotIn(key,saved.text)
        self.assertTrue((await self.client.get(url)).json()["openai"])
        self.assertEqual(engine.vault.load()["api_key"],key)
        with patch("local_ai.execute",new_callable=AsyncMock) as check:
            self.assertEqual((await self.client.post(url+"/test")).status_code,200)
            check.assert_awaited_once_with(engine,"ai_ready",{"provider":"openai"},None)
        password="private-proxy-password"
        config=dict(enabled=True,type="socks5",host="proxy.example.org",port=1080,
                    username="private-proxy-name",password=password)
        endpoint="/api/accounts/pc_this/proxy"
        relay=engine.relay
        with patch.object(engine,"client",return_value=AsyncMock()) as factory, patch.object(engine,"app_credentials",return_value=(12345,"fixture")):
            self.assertEqual((await self.client.put(endpoint,json={**config,"host":"127.0.0.1"})).status_code,409)
            response=await self.client.put(endpoint,json=config)
            self.assertEqual(response.status_code,200)
            self.assertTrue(response.json()["has_password"])
            self.assertNotIn(password,response.text)
            self.assertNotIn(password,(await self.client.get(endpoint)).text)
            self.assertTrue((await self.client.post(endpoint+"/check")).json()["ok"])
            factory.assert_called_with("",12345,"fixture",probe=True)
        relay.open.assert_awaited_once_with("openai")
        engine.sync.link.assert_awaited_once_with("transport",reason="changed")
        self.assertEqual(engine.vault.load()["proxy"],config)
        for secret in (key,password,config["username"],engine.state["session"]):
            self.assertNotIn(secret.encode(),engine.vault.path.read_bytes())
            self.assertNotIn(secret,str(engine.sync.mock_calls))
        self.assertFalse(self.remote)

    async def test_separate_reserve_qr_proof_and_local_removal(self):
        from telethon import types
        primary=await self.bind_local_account()
        self.assertEqual((await self.client.post("/api/windows/add",json={"reserve_id":"cloud"})).status_code,409)
        result=await self.client.post("/api/windows/add",json={"reserve_id":"pc_this"})
        self.assertEqual(result.status_code,200)
        candidate=self.host.engine
        self.assertIsNot(candidate,primary)
        candidate.state.update(tid=888,session="isolated-reserve-key",pin="332211",reserve_for="pc_this")
        candidate.tg,candidate.sync=AsyncMock(),AsyncMock()
        candidate.identity=AsyncMock(return_value=types.User(id=888,first_name="Test",username="fixture"))
        candidate.online=AsyncMock()
        candidate.save()
        primary.relay.link.side_effect=[{"code":"a"*20},{"id":"reserve-fixture"}]
        await candidate.tick()
        candidate.sync.link.assert_not_awaited()
        path="/api/windows/reserve/"
        self.assertEqual((await self.client.post(path+"code",json={"id":"pc_this"})).json()["code"],"a"*20)
        for body in ({"id":"pc_this","pin":"wrong"},{"id":"cloud","pin":"332211"},
                     {"id":"pc_this","pin":"332211","session":"forbidden"}):
            self.assertGreaterEqual((await self.client.post(path+"confirm",json=body)).status_code,400)
        tg = candidate.tg
        response=await self.client.post(path+"confirm",json={"id":"pc_this","pin":"332211"})
        self.assertEqual(response.json()["account_id"],"pc_this")
        tg.log_out.assert_not_awaited()
        self.assertIs(self.host.engine,primary)
        self.assertEqual(candidate.vault.load(),{})
        self.assertEqual(primary.vault.load()["reserves"]["888"]["session"],"isolated-reserve-key")
        self.assertNotIn("isolated-reserve-key",str(primary.relay.mock_calls))
        self.assertNotIn(b"isolated-reserve-key",primary.vault.path.read_bytes())
        await primary.reconcile_reserves({"888":"reserve-fixture"})
        self.assertIn("888",primary.state["reserves"])
        await primary.reconcile_reserves({})
        self.assertFalse(primary.vault.load()["reserves"])
        self.assertEqual(primary.state["session"],"test-only-local-session")
        self.assertFalse(self.remote)
