"""The PC initiates all HTTPS requests. One link per bound DPAPI vault."""
import asyncio
import secrets
import time

import httpx
from telethon import errors, events
from local_channels import ChannelError, LocalError
from telegram_data import user
from sync_api import check_outbound, protected_values, PrivateField
from telegram_ops import Refused, TelegramOperations


class Relay:
    def __init__(self, engine):
        self.engine = engine
        self.nonce = secrets.token_hex(16)
        self.poller = None
        self.operations = {}
        self.tasks = set()
        self.signals = {}
        self.closed = False
        self.suspended = False
        self.running = False
        self.authorized = set()
        self.slots = asyncio.Semaphore(8)
        self.plan = None

    async def link(self, route, **kwargs):
        if route in ("result","part","open","reserve"):
            check_outbound(kwargs,tuple(protected_values(self.engine.state)))
        return await self.engine.sync.link(route, instance=self.nonce, **kwargs)

    async def open(self, provider=None):
        e = self.engine
        await e.online()
        me = user(await e.identity(force=True))
        s = e.state
        result = await self.link("open", protocol=2, telegram_id=me["id"], name=me["name"],
                                 username=me["username"], provider=provider or s["provider"],
                                 active=bool(s.get("active")), **({"reconfigure":True} if provider else {}))
        if result.get("waiting"):
            return False
        aid = result.get("account_id")
        if (result.get("protocol") != 2 or not aid or s.get("aid") and aid != s["aid"] or
                s.get("binding_id") and s.get("binding_id") != result.get("binding_id")):
            raise LocalError("Подключение изменилось. Обновите список аккаунтов.")
        s.update(bound=True, pin="", link="", aid=aid, binding_id=result["binding_id"],
                 active=bool(result["running"]), protocol=2)
        for field in ("channels", "staged", "last", "sender_id", "news_enabled", "prompt"):
            s.pop(field, None)
        # Only the local deduplication ledger survives the v1 hand-off.
        s["jobs"] = {k:{f:j[f] for f in ("status","channel_id","post_id","mid","group","root","sent_as","body_hash","restored") if f in j}
                     for k,j in s.get("jobs",{}).items() if j.get("status") in ("sent","uncertain","deleted")}
        self.running = s["active"]
        e.save()
        if not self.poller or self.poller.done():
            self.poller = asyncio.create_task(self.listen())
        return True

    def bind(self, engine):
        if engine.tg is None:
            raise Refused("offline")
        ops = TelegramOperations(engine)
        self.operations[engine.state["tid"]] = ops
        if hasattr(engine.tg, "add_event_handler"):
            async def notice(event):
                item = event.message
                n = getattr(getattr(item,"peer_id",None), "channel_id", None)
                if (self.closed or not self.running or not item.post or n not in ops.public_ids
                        or item.id <= self.signals.get(n, 0)):
                    return
                try:
                    self.signals[n] = item.id
                    await self.link("signal", channel=n, post=item.id)
                except Exception:
                    # Regular server polling recovers missed hints.
                    pass
            engine.tg.add_event_handler(notice, events.NewMessage())
            ops.listener = notice
        return ops

    async def actor(self, tid):
        e = self.engine
        if tid != e.state["tid"]:
            e = await e.reserve(tid)
        if tid != e.state["tid"]:
            raise Refused()
        ops = self.operations.get(tid)
        if not ops or ops.tg is not e.tg:
            ops = self.bind(e)
        return ops

    async def listen(self):
        while not self.closed:
            try:
                packet = await self.link("poll")
                if "reserves" in packet:
                    async with self.engine.lock:
                        await self.engine.reconcile_reserves(packet["reserves"])
                self.running = bool(packet["running"])
                if self.running != self.engine.state["active"]:
                    self.engine.state["active"] = self.running
                    self.engine.save()
                if packet.get("ticket"):
                    task = asyncio.create_task(self.consume(packet))
                    self.tasks.add(task)
                    task.add_done_callback(self.tasks.discard)
                    if len(self.tasks) >= 12:
                        await asyncio.wait(self.tasks, return_when=asyncio.FIRST_COMPLETED)
            except (httpx.HTTPStatusError, KeyError, ValueError):
                # Reauthenticate against the current binding after a server restart.
                self.suspended = True
                self.engine.next_poll = time.monotonic()+2
                return
            except Exception:
                if not self.closed:
                    await asyncio.sleep(3)

    async def consume(self, packet):
        ticket, op = packet["ticket"], packet["op"]
        authorized = False

        async def authorize():
            nonlocal authorized
            if self.closed or authorized:
                raise Refused()
            response = await self.link("authorize", ticket=ticket)
            if not response.get("allowed") or self.closed:
                raise Refused()
            authorized = True
            self.authorized.add(ticket)

        result = {}
        try:
            async with self.slots:
                if self.closed:
                    return
                data = packet["data"]
                if op in ("ai", "ai_ready", "models", "thread_clear","openai"):
                    from local_ai import execute
                    async def part(kind, data):
                        return await self.link("part",ticket=ticket,kind=kind,data=data)
                    value = await execute(self.engine, op, data, part)
                else:
                    ops = await self.actor(packet["actor"])
                    if op == "restriction":
                        from local_restrictions import check_status
                        value = await check_status(ops, data, authorize)
                    elif op == "verification":
                        from local_restrictions import verify
                        async with ops.lock:
                            value = await verify(ops, data, authorize)
                    else:
                        value = await ops.run(op, data, authorize)
                check_outbound(value,tuple(protected_values(self.engine.state)))
            result = {"data":value}
        except PrivateField:
            result = {"error":"unknown" if authorized else "refused"}
        except Refused as exc:
            result = {"error":exc.code}
        except errors.RPCError as exc:
            result = dict(error=type(exc).__name__, seconds=min(31536000, int(getattr(exc, "seconds", 0))))
        except ChannelError:
            result = {"error":"missing"}
        except LocalError:
            result = {"error":"offline"}
        except Exception:
            # Never send stack traces, subprocess output or exception text.
            result = {"error":"unknown" if authorized else ("cli" if op.startswith("ai") else "refused")}
        finally:
            self.authorized.discard(ticket)
        for attempt in range(3):
            try:
                await self.link("result", ticket=ticket, **result)
                return
            except Exception:
                if self.closed:
                    return
                await asyncio.sleep(attempt+1)

    async def stop(self):
        self.closed = True
        if self.poller:
            self.poller.cancel()
            await asyncio.gather(self.poller, return_exceptions=True)
        if self.tasks:
            if self.authorized:
                await asyncio.wait(self.tasks, timeout=5)
            for task in list(self.tasks):
                task.cancel()
            await asyncio.gather(*self.tasks, return_exceptions=True)
        for ops in self.operations.values():
            if hasattr(ops, "listener"):
                ops.tg.remove_event_handler(ops.listener)
        if self.engine.sync and self.poller:
            try:
                async with asyncio.timeout(2):
                    await self.link("close")
            except Exception:
                pass
