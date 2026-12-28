"""The entire Telegram operation allowlist. No generic invoke or private dialog API."""
import asyncio
import base64
from datetime import datetime, timezone
import hashlib
import re
import time

from telethon import errors, functions, types, utils

import telegram_data as dto
from local_channels import public
from telegram_news import GetForYouRequest, public_groups, verify_reader


class Refused(Exception):
    def __init__(self, code="refused"):
        super().__init__(code)
        self.code = code


def check(value, code="refused"):
    if not value:
        raise Refused(code)


def number(v, low=1, high=2**31-1):
    check(type(v) is int and low <= v <= high)
    return v


def channel_id(v):
    return number(v, high=2**52-1)


def group_valid(group):
    return isinstance(group, types.Channel) and group.megagroup and not group.broadcast


class TelegramOperations:
    def __init__(self, engine):
        self.e = engine
        self.tg = engine.tg
        self.groups = {}
        self.media = {}
        self.public_ids = set()
        self.history_roots = set()
        self.lock = asyncio.Lock()
        self.media_lock = asyncio.Lock()

    async def source(self, ref):
        check(isinstance(ref, dict) and not (ref.keys() - {"name", "source", "group"}))
        check(isinstance(ref.get("name"), str) and re.fullmatch("[A-Za-z][A-Za-z0-9_]{3,32}", ref["name"]))
        source = await self.e.channel(ref["name"])
        check(public(source) and ("source" not in ref or channel_id(ref["source"]) == source.id), "missing")
        self.public_ids.add(source.id)
        return source

    def remember_group(self, source, group):
        check(group_valid(group), "missing")
        self.groups[source.id] = (time.monotonic()+180, group)
        return group

    async def resolve(self, ref):
        source = await self.source(ref)
        if "group" not in ref:
            return source
        gid = channel_id(ref["group"])
        cached = self.groups.get(source.id)
        if cached and cached[0] > time.monotonic() and cached[1].id == gid:
            return cached[1]
        result = await self.tg(functions.channels.GetFullChannelRequest(source))
        check(result.full_chat.linked_chat_id == gid, "missing")
        group = next((c for c in result.chats if c.id == gid), None)
        return self.remember_group(source, group)

    async def thread(self, ref, post):
        source = await self.source(ref)
        result = await self.tg(functions.messages.GetDiscussionMessageRequest(source, number(post)))
        check(result.messages, "target")
        root = result.messages[-1]
        gid = getattr(root.peer_id, "channel_id", None)
        fwd = root.fwd_from
        check(gid and ref.get("group", gid) == gid and
              getattr(getattr(fwd, "from_id", None), "channel_id", None) == source.id and
              fwd.channel_post == post, "target")
        group = self.remember_group(source, next((g for g in result.chats if g.id == gid), None))
        return source, group, root

    async def run(self, op, data, authorize):
        await self.e.online()
        if op in ("me", "ping"):
            return dto.user(await self.e.identity(force=op == "me"))
        if op == "channel":
            return dto.channel(await self.resolve(data))
        if op == "info":
            entity = await self.resolve(data)
            result = await self.tg(functions.channels.GetFullChannelRequest(entity))
            info = result.full_chat
            linked = info.linked_chat_id
            chats = [c for c in result.chats if c.id == entity.id or
                     (c.id == linked and (public(c) or group_valid(c)))]
            if public(entity):
                other = next((c for c in chats if c.id == linked and group_valid(c)), None)
                if other:
                    self.remember_group(entity, other)
            return dict(chats=list(map(dto.channel, chats)), info=dto.full(info),
                        source=data.get("source") or entity.id)
        if op == "messages":
            return await self.messages(data)
        if op == "media":
            async with self.media_lock:
                return await self.download(data)
        if op == "avatar":
            return await self.avatar(data)
        if op == "discussion":
            source, group, root = await self.thread(data["ref"], data["post"])
            return dict(source=source.id, root=dto.message(root), chat=dto.channel(group))
        if op in ("replies", "own_comments"):
            root, limit = number(data["root"]), number(data["limit"], 1, 100)
            if "history" in data["ref"]:
                from local_history import peer
                group = peer(self,data["ref"])
                check(op=="own_comments" and (group.channel_id,root) in self.history_roots)
            else:
                group = await self.resolve(data["ref"])
                check(group_valid(group))
            if op == "replies":
                result = await self.tg(functions.messages.GetRepliesRequest(
                    utils.get_input_peer(group), root, 0, 0, 0, limit, 0, 0, 0))
            else:
                result = await self.tg(functions.messages.SearchRequest(
                    peer=group, q="", from_id=types.InputPeerSelf(), top_msg_id=root,
                    filter=types.InputMessagesFilterEmpty(), min_date=None, max_date=None,
                    offset_id=number(data["offset"]), add_offset=0, limit=limit,
                    max_id=number(data["maximum"]), min_id=root, hash=0))
            return dict(items=[dto.message(m) for m in result.messages if op=="replies" or
                               m.sender_id==self.e.state["tid"]],
                        bots=[u.id for u in getattr(result, "users", []) if getattr(u, "bot", False)])
        if op in ("history_dialogs","history_replies","history"):
            from local_history import dialogs, replies, history
            if op=="history_dialogs":
                return await dialogs(self)
            return await (replies(self,data) if op=="history_replies" else history(self,data))
        if op == "folders":
            folders = await self.e.folders()
            return dict(folders=folders, channels=[dto.channel(c) for c in self.e.dialog_channels.values()])
        if op == "authors":
            owned = await self.e.authors(force=True)
            return dict(items=[dto.channel(c) for k, c in owned.items() if k])
        if op == "senders":
            group = await self.resolve(data)
            check(group_valid(group))
            result = await self.tg(functions.channels.GetSendAsRequest(utils.get_input_peer(group)))
            me = await self.e.identity()
            channels = [c for c in result.chats if public(c)]
            owners = {str(utils.get_peer_id(c)) for c in channels} | {str(me.id)}
            return dict(items=list(map(dto.channel, channels)), me=dto.user(me),
                        peers=[[utils.get_peer_id(p.peer), bool(p.premium_required)] for p in result.peers
                               if str(utils.get_peer_id(p.peer)) in owners])
        if op == "member":
            entity = await self.resolve(data)
            check(group_valid(entity))
            p = await self.tg.get_permissions(entity, "me")
            return dict(id=self.e.state["tid"], admin=bool(p.is_admin), left=bool(p.has_left))
        if op == "news":
            verify_reader(await self.e.identity(force=True), self.e.state["tid"])
            groups = list(public_groups(await self.tg(GetForYouRequest(10))))[:10]
            return dict(chats=[dto.channel(self.e.remember_channel(c)) for c, _, _ in groups],
                        items=[[dto.message(m) for m in parts] for _, _, parts in groups])
        if op in ("search", "similar"):
            if op == "search":
                q = data["query"]
                check(isinstance(q, str) and 1 <= len(q) <= 150)
                found = await self.tg(functions.contacts.SearchRequest(q=q, limit=20))
                ids = {p.channel_id for p in found.results if isinstance(p, types.PeerChannel)}
            else:
                entity = await self.source(data)
                found = await self.tg(functions.channels.GetChannelRecommendationsRequest(channel=entity))
                ids = None
            return dict(items=[dto.channel(self.e.remember_channel(c)) for c in found.chats
                               if public(c) and (ids is None or c.id in ids)])
        if op == "stats":
            return await self.stats(data)
        if op in ("join", "publish", "delete", "archive", "restore"):
            async with self.lock:
                return await self.write(op, data, authorize)
        raise Refused()

    async def messages(self, data):
        entity = await self.resolve(data["ref"])
        if "ids" in data:
            ids = data["ids"]
            check(isinstance(ids, list) and 0 < len(ids) <= 100)
            rows = await self.tg.get_messages(entity, ids=[number(mid) for mid in ids])
        else:
            stamp = number(data["date"], 0, 2**36)
            options = dict(limit=number(data["limit"], 1, 100), offset_id=number(data["offset"], 0),
                           min_id=number(data["minimum"], 0), max_id=number(data["maximum"], 0),
                           reverse=data.get("reverse") is True,
                           offset_date=datetime.fromtimestamp(stamp, timezone.utc) if stamp else None)
            if data.get("own") is True:
                options["from_user"] = "me"
            rows = [m async for m in self.tg.iter_messages(entity, **options)]
        items = [dto.message(m) for m in rows]
        if "ids" not in data:
            items = [item for item in items if item]
        return dict(items=items)

    async def avatar(self, data):
        if "own" in data:
            check(isinstance(data["own"], str))
            entity = (await self.e.authors()).get(data["own"])
        else:
            entity = await self.resolve(data["ref"])
            if "author" in data:
                check(group_valid(entity))
                m = await self.tg.get_messages(entity, ids=number(data["author"]))
                check(m and m.reply_to)
                entity = await m.get_sender()
        check(entity, "missing")
        result = await self.tg.download_profile_photo(entity, file=bytes, download_big=False)
        check(not result or len(result) <= 2*1024*1024, "large")
        return dict(image=base64.b64encode(result or b"").decode("ascii"))

    async def download(self, data):
        mid, thumb = number(data["message"]), data.get("thumb")
        historical = "history" in data["ref"]
        if historical:
            from local_history import peer
            entity = peer(self,data["ref"])
            gid = entity.channel_id
        else:
            entity = await self.resolve(data["ref"])
            gid = entity.id
        check(thumb is None or thumb == -1 or isinstance(thumb, str) and re.fullmatch("[a-zA-Z]", thumb))
        limit, size = 128*1024*1024, 2*1024*1024
        offset = number(data["offset"], 0, limit)
        key = (gid, mid, thumb)
        now = time.monotonic()
        self.media = {k:v for k,v in self.media.items() if v[0] > now}
        if not offset:
            m = await self.tg.get_messages(entity, ids=mid)
            if historical:
                from local_history import forwarded
                check(forwarded(m,gid))
                if (gid,mid) not in self.history_roots:
                    records = await self.tg(functions.messages.SearchRequest(peer=entity,q="",
                        from_id=types.InputPeerSelf(),top_msg_id=mid,filter=types.InputMessagesFilterEmpty(),
                        min_date=None,max_date=None,offset_id=0,add_offset=0,limit=1,max_id=0,min_id=mid,hash=0))
                    check(any(entry.sender_id==self.e.state["tid"] and
                              getattr(entry.reply_to,"reply_to_msg_id",None)==mid for entry in records.messages))
                    self.history_roots.add((gid,mid))
            check(m and (m.photo or m.document), "missing")
            if m.document:
                check((m.document.mime_type or "").startswith(("image/", "video/")))
                if thumb is None:
                    check(0 < m.document.size <= limit, "large")
            check(sum(len(v[1]) for v in self.media.values()) <= limit, "large")
            raw = await self.tg.download_media(m, file=bytes, thumb=thumb)
            check(raw and len(raw) <= limit, "large")
        else:
            check(key in self.media, "missing")
            _, raw, expected = self.media.pop(key)
            check(offset == expected)
        chunk = raw[offset:offset+size]
        more = offset+size < len(raw)
        if more:
            self.media[key] = (now+180, raw, offset+size)
        return dict(chunk=base64.b64encode(chunk).decode("ascii"), more=more)

    async def stats(self, data):
        entity = await self.source(data)
        info = (await self.tg(functions.channels.GetFullChannelRequest(entity))).full_chat
        check(info.can_view_stats)
        dc = info.stats_dc
        async def invoke(fn):
            if not dc or dc == self.tg.session.dc_id:
                return await self.tg(fn)
            # DC authorizations are created, used and returned inside Telethon on this PC.
            sender = await self.tg._borrow_exported_sender(dc)
            try:
                return await self.tg._call(sender, fn)
            finally:
                await self.tg._return_exported_sender(sender)
        result = await invoke(functions.stats.GetBroadcastStatsRequest(utils.get_input_channel(entity)))
        graph = result.views_by_source_graph
        if isinstance(graph, types.StatsGraphAsync):
            graph = await invoke(functions.stats.LoadAsyncGraphRequest(graph.token))
        check(isinstance(graph, types.StatsGraph) and len(graph.json.data) < 4_000_000, "missing")
        return dict(graph=graph.json.data)

    async def sender(self, group, sender_id):
        if sender_id == "":
            return types.InputPeerSelf()
        check(isinstance(sender_id, str))
        own = (await self.e.authors(force=True)).get(sender_id)
        check(own and public(own) and own.creator, "sender")
        advertised = await self.tg(functions.channels.GetSendAsRequest(utils.get_input_peer(group)))
        check(any(str(utils.get_peer_id(p.peer)) == sender_id for p in advertised.peers), "sender")
        return utils.get_input_peer(own)

    async def write(self, op, data, authorize):
        s = self.e.state
        joined = s.setdefault("joined", {})
        if op == "archive":
            group = await self.resolve(data)
            check(group_valid(group) and joined.get(str(group.id), 0) > time.time()-7*86400)
            await authorize()
            await self.tg(functions.folders.EditPeerFoldersRequest([
                types.InputFolderPeer(peer=utils.get_input_peer(group), folder_id=1)]))
            joined.pop(str(group.id), None)
            self.e.save()
            return dict(ok=True)
        cid = data["comment"]
        check(isinstance(cid, str) and re.fullmatch(r"[a-f0-9]{24,64}", cid))
        source, group, root = await self.thread(data["ref"], data["post"])
        check(number(data["root"]) == root.id, "target")
        if op == "join":
            await authorize()
            joined[str(group.id)] = time.time()
            self.e.save()
            try:
                await self.tg(functions.channels.JoinChannelRequest(utils.get_input_peer(group)))
            except errors.InviteRequestSentError:
                raise
            except Exception:
                joined.pop(str(group.id), None)
                self.e.save()
                raise
            return dict(ok=True)
        body = data["body"]
        check(isinstance(body, str) and body.strip() and len(body) <= 4096)
        reply = number(data["reply"])
        jobs = s.setdefault("jobs", {})
        prior = jobs.get(cid) or {}
        if op == "delete":
            message_id = number(data["sent"])
            own = await self.tg.get_messages(group, ids=message_id)
            header = getattr(own, "reply_to", None)
            check(own and own.out and own.message == body and
                  str(own.sender_id) == str(data["sender"] or s["tid"]) and
                  getattr(header, "reply_to_msg_id", 0) == reply and
                  (reply == root.id or getattr(header, "reply_to_top_id", 0) == root.id))
            check(not prior.get("mid") or prior["mid"] == message_id)
            await authorize()
            await self.tg(functions.channels.DeleteMessagesRequest(group, [message_id]))
            jobs[cid] = dict(status="deleted", mid=message_id)
            self.e.save()
            return dict(ok=True)
        check(op in ("publish","restore") and not getattr(group, "send_paid_messages_stars", 0))
        if op == "restore":
            check(prior.get("status")=="sent" and prior.get("mid")==number(data["original"])
                  and prior.get("group")==group.id and prior.get("post_id")==data["post"]
                  and prior.get("root")==root.id and not prior.get("restored")
                  and prior.get("body_hash")==hashlib.sha256(body.encode()).hexdigest()
                  and prior.get("sent_as")== (data["sender"] or s["tid"]))
            original = await self.tg.get_messages(group,ids=prior["mid"])
            check(not original or isinstance(original,types.MessageEmpty))
        else:
            check(prior.get("status") not in ("sent", "deleted", "uncertain"), "unknown")
        random_id = number(data["random"], 1, 2**63-1)
        post = await self.tg.get_messages(source, ids=data["post"])
        check(post and post.id==data["post"],"target")
        digest = lambda value:hashlib.sha256(value.encode()).hexdigest()
        if digest(post.message or "") != data["digest"]:
            check(data.get("album") is True and post.grouped_id,"target")
            window = list(range(max(1,post.id-9),post.id+10))
            parts = [m for m in await self.tg.get_messages(source,ids=window)
                     if m and m.grouped_id==post.grouped_id and m.post and m.message]
            check(data["digest"] in {digest("\n".join(m.message for m in group)) for group in
                                     (parts,list(reversed(parts)))}, "target")
        if reply != root.id:
            m = await self.tg.get_messages(group, ids=reply)
            h = getattr(m, "reply_to", None)
            check(m and not m.out and m.message == data["quote"] and
                  getattr(h, "reply_to_msg_id", 0) == root.id and
                  getattr(h, "reply_to_top_id", None) in (None, root.id) and
                  getattr(getattr(h, "reply_to_peer_id", None), "channel_id", group.id) == group.id, "target")
        send_as = await self.sender(group, data["sender"])
        request = functions.messages.SendMessageRequest(peer=utils.get_input_peer(group),
                  message=body, random_id=random_id, no_webpage=True, send_as=send_as,
                  reply_to=types.InputReplyToMessage(reply_to_msg_id=reply))
        await authorize()
        # Persist the uncertainty *before* the only mutating call. A lost receipt must not replay it.
        record = dict(status="uncertain", channel_id=source.id, post_id=post.id, root=root.id,
                      group=group.id, sent_as=data["sender"] or s["tid"], restored=op=="restore",
                      body_hash=hashlib.sha256(body.encode()).hexdigest())
        jobs[cid] = record
        self.e.save()
        try:
            result = await self.tg(request)
        except errors.RPCError as exc:
            if not isinstance(exc, (errors.ServerError, errors.RandomIdDuplicateError)):
                if prior:
                    jobs[cid] = prior
                else:
                    jobs.pop(cid, None)
                self.e.save()
            raise
        message_id = dto.receipt(result, random_id, group.id, body, reply)
        check(message_id > 0, "unknown")
        record.update(mid=message_id, status="sent")
        self.e.save()
        return dict(mid=message_id)
