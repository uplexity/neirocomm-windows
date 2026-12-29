"""Offline tests only. No real Telegram, neirocomm, browser or AI requests."""
import json
import os
from pathlib import Path
import secrets
import tempfile
import time
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock, Mock, patch
import httpx
from telethon import types, errors
from telethon.sessions import StringSession
from telethon.crypto import AuthKey
from engine import Engine, LocalError
from sync_api import Sync, ORIGIN
from vault import Vault


class Tests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Vault(Path(self.temp.name))
        self.cid = secrets.token_hex(12)
        self.requests = []
        self.device = secrets.token_urlsafe(32)
        self.tg_secret = "TEST_SESSION_"+secrets.token_hex(24)
        self.cli_secret = "TEST_CLI_"+secrets.token_hex(24)
        self.api_secret = secrets.token_hex(16)
        def handle(request):
            self.requests.append(request)
            if request.url.path.endswith("/pair"):
                return httpx.Response(200,json={"bot":"test_bot"})
            if request.url.path.endswith("/link/open"):
                return httpx.Response(200,json=dict(account_id="pc_id",binding_id="",protocol=2,running=False))
            return httpx.Response(200,json={})
        self.sync = Sync(self.device, transport=httpx.MockTransport(handle))
        self.addAsyncCleanup(self.sync.close)
        self.vault.save(dict(session=self.tg_secret,api_hash=self.api_secret,device=self.device,
                             tid=12345,channel="channel",channel_id=456,last=0,bound=True,
                             provider="codex",binary="C:/cli/codex.exe",active=True,jobs={}))
        self.engine = Engine(self.vault, lambda *_:None)
        self.engine.sync = self.sync

    async def test_outbound_contract(self):
        from relay import Relay
        e=self.engine
        e.state.update(api_key=self.cli_secret,proxy={"password":"private-proxy"},channels={"legacy":{}})
        e.tg=Mock()
        e.online=AsyncMock()
        e.identity=AsyncMock(return_value=types.User(id=12345,first_name="Test",username="fixture"))
        e.relay=Relay(e)
        e.relay.listen=AsyncMock()
        await e.relay.open()
        self.assertEqual(e.state["protocol"],2)
        self.assertNotIn("channels",e.state)
        self.assertEqual(len(self.requests),1)
        req=self.requests[0]
        self.assertEqual(str(req.url),ORIGIN+"link/open")
        self.assertEqual(set(json.loads(req.content)),{"protocol","instance","provider","active","telegram_id","name","username"})
        for secret in (self.cli_secret,self.api_secret,self.tg_secret,"private-proxy",e.state["binary"]):
            self.assertNotIn(secret,str(req.content)+str(req.headers))
        with self.assertRaises(ValueError):
            await self.sync.link("shell")
        await e.stop_relay()

    async def test_private_values_blocked_before_https(self):
        from relay import Relay
        from sync_api import PrivateField
        e=self.engine
        e.state.update(api_key=self.cli_secret,proxy={"password":"password-fixture"},
                       reserves={"1":{"session":"another-local-telegram"}},
                       claude_threads={"handle":"a-local-authenticated-thread"})
        relay=Relay(e)
        for name in ("Session", "auth_key","phone_code_hash","access_hash","password",
                     "access_token","api_key","authorization","credentials","session_id"):
            with self.assertRaises(PrivateField):
                await self.sync.link("result",data={"items":[{name:"x"}]})
        for secret in (self.tg_secret,self.cli_secret,self.api_secret,"another-local-telegram",
                       "a-local-authenticated-thread","password-fixture",e.state["binary"]):
            with self.assertRaises(PrivateField):
                await relay.link("result",data={"items":[{"text":"prefix "+secret+" suffix"}]})
            with self.assertRaises(PrivateField):
                await relay.link("part",kind="delta",data={"text":secret})
        self.assertEqual(self.requests, [])
        await relay.link("result",data={"items":[{"text":"Обычный комментарий"}]})
        self.assertEqual(len(self.requests),1)

    async def test_public_folder_omits_private_dialogs(self):
        e=self.engine
        e.online=AsyncMock()
        channel=types.Channel(id=42,title="Public",date=None,photo=types.ChatPhotoEmpty(),username="public_test",broadcast=True,access_hash=123456789)
        private=types.Channel(id=43,title=self.tg_secret,date=None,photo=types.ChatPhotoEmpty(),broadcast=True)
        group=types.Channel(id=44,title=self.tg_secret,date=None,photo=types.ChatPhotoEmpty(),megagroup=True,username="private_group")
        async def dialogs():
            for c in (channel,private,group,types.User(id=1,first_name=self.tg_secret)):
                yield SimpleNamespace(id=c.id,entity=c,dialog=None)
        e.tg=AsyncMock(return_value=SimpleNamespace(filters=[SimpleNamespace(id=3,title="Public",broadcasts=True)]))
        e.tg.iter_dialogs=dialogs
        folders=await e.folders()
        self.assertEqual(folders,[dict(id=3,title="Public",channels=[dict(id=42,title="Public",username="public_test")])])
        self.assertNotIn("123456789",json.dumps(folders))

    async def test_qr_refresh_and_restart(self):
        from asyncio import TimeoutError
        vault=self.vault
        vault.save({})
        events=[]
        engine=Engine(vault,lambda name,data: events.append((name,data)))
        session=StringSession()
        session.set_dc(2,"149.154.167.51",443)
        session.auth_key=AuthKey(secrets.token_bytes(256))
        qr=SimpleNamespace(url="tg://login?token=local-only",wait=AsyncMock(side_effect=[TimeoutError(),None]),
                           recreate=AsyncMock())
        telegram=SimpleNamespace(api_id=123456,api_hash=self.api_secret,session=session,
            get_me=AsyncMock(return_value=SimpleNamespace(id=12345,bot=False)),
            connect=AsyncMock(),qr_login=AsyncMock(return_value=qr))
        transport=self.sync.http._transport
        def factory(key):
            return Sync(key,transport=transport)
        with patch("engine.registration",return_value=(123456,self.api_secret)), \
                patch("engine.Sync",side_effect=AssertionError("No VPS requests during login")), \
                patch.object(engine,"client",return_value=telegram) as init:
            await engine.boot()
            init.assert_not_called()
            self.assertEqual(events,[])
            await engine.login()
            init.assert_called_once_with("",123456,self.api_secret)
        self.assertFalse(self.requests)
        self.assertIsNone(engine.sync)
        self.assertEqual([e[0] for e in events if e[0]!="status"],["qr","qr","pair"])
        with patch("engine.Sync",side_effect=factory):
            await engine.pair("a"*20)
        self.addAsyncCleanup(engine.sync.close)
        qr.recreate.assert_awaited_once()
        stored=vault.load()
        self.assertNotIn(self.api_secret,json.dumps(stored))
        self.assertNotIn("api_hash",stored)
        self.assertEqual(stored["session"],session.save())
        self.assertEqual(len(self.requests),1)
        for req in self.requests:
            for private in (self.api_secret,session.save(),qr.url):
                self.assertNotIn(private.encode(),req.content)
        stored.update(bound=True,api_hash=self.api_secret,api_id=98765)
        vault.save(stored)
        resumed=Engine(vault,lambda *_: None)
        with patch("engine.Sync",side_effect=factory), patch("engine.registration",return_value=(123456,self.api_secret)):
            with patch("relay.Relay.open",new_callable=AsyncMock) as start:
                await resumed.boot()
                start.assert_awaited_once()
        self.assertNotIn("api_id",vault.load())
        self.assertEqual(resumed.tg.api_id,123456)
        self.addAsyncCleanup(resumed.sync.close)
        self.assertEqual(resumed.tg.session.save(),session.save())
        self.assertNotIn("api_hash",vault.load())
        self.assertEqual([r.url.path.split("/")[-1] for r in self.requests],["pair"])

    async def test_two_factor_stays_local(self):
        self.vault.save({})
        events=[]
        e=Engine(self.vault,lambda name,data:events.append((name,data)))
        second=secrets.token_hex(10)
        qr=SimpleNamespace(url="tg://login?token=local",wait=AsyncMock(side_effect=errors.SessionPasswordNeededError(None)))
        tg=SimpleNamespace(api_id=123456,api_hash=self.api_secret,session=SimpleNamespace(save=lambda:self.tg_secret),
            get_me=AsyncMock(return_value=SimpleNamespace(id=45,bot=False)),
            connect=AsyncMock(),qr_login=AsyncMock(return_value=qr),sign_in=AsyncMock())
        with patch("engine.registration",return_value=(123456,self.api_secret)), \
                patch.object(e,"client",return_value=tg):
            await e.login()
            self.assertEqual(events[-1][0],"password")
            self.assertEqual(self.vault.load(),{})
            await e.password(second)
        self.assertIsNone(e.sync)
        tg.sign_in.assert_awaited_once_with(password=second)
        self.assertNotIn(second,json.dumps(self.vault.load()))
        self.assertFalse(any(second.encode() in r.content for r in self.requests))

    async def test_missing_registration_does_not_contact_service(self):
        self.vault.save({})
        e=Engine(self.vault,lambda *_:None)
        with patch("engine.registration",side_effect=ValueError("missing")), \
                patch.object(e,"client",Mock()) as init:
            with self.assertRaises(LocalError):
                await e.login()
            init.assert_not_called()
        self.assertFalse(self.vault.load())

    def test_private_config_validation(self):
        import app_config
        samples=[b"{}", b"not json", b"null", b"[]",
                 app_config.LOCAL.with_name("config.example.json").read_bytes()]
        for data in samples:
            with self.assertRaises(ValueError):
                app_config.read_config(data)
        for api_id in (True,0,"1;danger","123 ",2**31):
            with self.assertRaises(ValueError):
                app_config.validate(api_id,self.api_secret)
        with self.assertRaises(ValueError):
            app_config.validate(123456,self.api_secret+"x")
        raw=json.dumps(dict(api_id=123456,api_hash=self.api_secret))
        self.assertEqual(app_config.read_config(raw),(123456,self.api_secret))

    def test_registration_is_private_and_cached_only_after_confirmation(self):
        from app_config import installed_registration
        from vault import _crypt
        root = Path(self.temp.name)
        secret = secrets.token_hex(32)
        grant = root / "updates.bin"
        profile = root / "telegram.bin"
        calls = []
        def handle(req):
            calls.append(req)
            self.assertEqual(str(req.url),"https://api.neirocomm.ru/api/desktop/windows/client-config")
            self.assertEqual(req.headers["Authorization"],"Bearer "+secret)
            self.assertNotIn("cookie",req.headers)
            self.assertFalse(req.content)
            return reply
        def load():
            return installed_registration(root,transport=httpx.MockTransport(handle))
        with self.assertRaises(FileNotFoundError):
            load()
        self.assertFalse(calls)
        grant.write_bytes(_crypt(secret.encode(),False))
        for code in (401,402,403):
            reply=httpx.Response(code)
            with self.assertRaises(PermissionError):
                load()
        reply=httpx.Response(302,headers={"Location":"https://github.com/"})
        with self.assertRaises(httpx.HTTPStatusError):
            load()
        self.assertEqual(len(calls),4)
        for payload in (b"{}",b"x"*513):
            reply=httpx.Response(200,content=payload)
            with self.assertRaises(ValueError):
                load()
        self.assertFalse(profile.exists())
        reply=httpx.Response(200,json=dict(api_id=123456,api_hash=self.api_secret))
        self.assertEqual(load(),(123456,self.api_secret))
        self.assertNotIn(self.api_secret.encode(),profile.read_bytes())
        self.assertNotIn(secret.encode(),profile.read_bytes())
        grant.unlink()
        self.assertEqual(load(),(123456,self.api_secret))
        self.assertEqual(len(calls),7)

    def test_full_download_imports_itself_only_outside_installation(self):
        import main, sys
        from app_config import VERSION
        root=Path(self.temp.name)
        app=root/"app.exe"
        installed=root/"neirocomm"/"app"/"versions"/VERSION/"neirocomm.exe"
        config=SimpleNamespace(PERSONAL=False)
        with patch.dict(sys.modules,{"_neirocomm_build":config}), patch.dict(os.environ,LOCALAPPDATA=str(root)), \
             patch("main.bundled_hash",return_value="good"), patch("main.digest",return_value="bad") as sha, \
             patch("subprocess.run") as run, patch.object(sys,"executable",str(app)):
            self.assertEqual(main.install_download(),11)
            run.assert_not_called()
            sha.return_value="good"
            main.install_download()
            self.assertEqual(run.call_args.args[0],[str(main.BUNDLED),"--package",str(app)])
            with patch.object(sys,"executable",str(installed)):
                self.assertIsNone(main.install_download())
            config.PERSONAL=True
            self.assertIsNone(main.install_download())
            run.assert_called_once()

    async def test_dpapi(self):
        self.assertEqual(self.vault.load()["session"],self.tg_secret)
        raw=self.vault.path.read_bytes()
        for key in (self.tg_secret,self.device,self.api_secret):
            self.assertNotIn(key.encode(),raw)
        self.vault.path.write_bytes(raw[:-2]+bytes([raw[-2]^1,raw[-1]]))
        with self.assertRaises(OSError):
            self.vault.load()

    async def test_no_redirect(self):
        calls=[]
        def handle(req):
            calls.append(req)
            return httpx.Response(307,headers={"location":"https://example.invalid/"})
        sync=Sync(self.device,transport=httpx.MockTransport(handle))
        with self.assertRaises(httpx.HTTPStatusError):
            await sync.link("poll",instance="a"*32)
        await sync.close()
        self.assertEqual(len(calls),1)

    async def test_dangerous_operations_rejected(self):
        from telegram_ops import Refused, TelegramOperations
        e=self.engine
        e.online=AsyncMock()
        e.tg=AsyncMock()
        e.channel=AsyncMock()
        ops=TelegramOperations(e)
        auth=AsyncMock()
        for op,data in (("shell",{}),("messages",{"ref":{"peer":123}}),
                        ("channel",{"name":"@login"}),("avatar",{"ref":{"name":"test","path":"C:"}}),
                        ("send_message",{"text":self.tg_secret}),("deleteHistory",{})):
            with self.assertRaises(Refused):
                await ops.run(op,data,auth)
        e.tg.assert_not_awaited()
        e.channel.assert_not_awaited()
        auth.assert_not_awaited()

    async def test_ambiguous_delivery_is_not_retried(self):
        import hashlib
        from telegram_ops import Refused, TelegramOperations
        e=self.engine
        e.online=AsyncMock()
        e.tg=AsyncMock(side_effect=TimeoutError())
        e.tg.get_messages.return_value=SimpleNamespace(id=55,message="Post")
        ops=TelegramOperations(e)
        ops.thread=AsyncMock(return_value=(SimpleNamespace(id=7),types.Channel(id=77,title='Discussion',date=None,photo=types.ChatPhotoEmpty(),megagroup=True,access_hash=50),SimpleNamespace(id=123)))
        auth=AsyncMock()
        data=dict(ref={},comment=self.cid,post=55,root=123,sender="",reply=123,random=987,
                  body="test",digest=hashlib.sha256(b"Post").hexdigest())
        with self.assertRaises(TimeoutError):
            await ops.run("publish",data,auth)
        self.assertEqual(self.vault.load()["jobs"][self.cid]["status"],"uncertain")
        with self.assertRaises(Refused):
            await ops.run("publish",data,auth)
        auth.assert_awaited_once()
        e.tg.assert_awaited_once()

    async def test_refuse_provider_or_filename_substitution(self):
        import local_ai
        from telegram_ops import Refused
        e=self.engine
        e.state["binary"]=str(Path(self.temp.name)/"other.exe")
        with patch.dict(os.environ,{"OPENAI_API_KEY":self.cli_secret,"TG_SESSION":self.tg_secret}):
            self.assertNotIn(self.cli_secret,str(local_ai.environment()))
            self.assertNotIn(self.tg_secret,str(local_ai.environment()))
        with patch("local_ai.asyncio.create_subprocess_exec") as start:
            for spec in ({"provider":"claude"},{"provider":"codex","binary":"other.exe"}):
                with self.assertRaises(Refused):
                    await local_ai.execute(e,"ai_ready",spec,None)
            start.assert_not_called()


if __name__=="__main__":
    main(verbosity=2)
