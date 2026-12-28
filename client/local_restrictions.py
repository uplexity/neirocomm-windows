"""Small fixed operations for Telegram's official account-status bot."""
import asyncio
from datetime import datetime, timezone
import time

from telethon import types, functions

from telegram_ops import check, number, Refused

BOT_ID = 178220800


async def check_status(ops, data, authorize):
    tg, s = ops.tg, ops.e.state
    action = data["action"]
    if not getattr(ops, "status_peer", None):
        result = await tg(functions.contacts.ResolveUsernameRequest("SpamBot"))
        bot = next(u for u in result.users if u.id == result.peer.user_id)
        check(bot.bot and bot.id == BOT_ID and (bot.username or "").lower()=="spambot")
        ops.status_peer = types.InputPeerUser(bot.id, bot.access_hash)
    peer = ops.status_peer
    sent = s.setdefault("status_checks", {})
    if action == "history":
        rows = await tg.get_messages(peer, limit=20)
        items = []
        previous = None
        for row in reversed(rows):
            outgoing = bool(row.out)
            # No outgoing text or arbitrary historical replies are exported.
            own = str(row.id) in sent
            relevant = not outgoing and previous and str(previous) in sent
            text = (row.message or "")[:4096] if relevant else ""
            if relevant:
                sent[str(previous)] = row.id
                ops.e.save()
            items.append(dict(id=row.id, out=outgoing, text=text, date=int(row.date.timestamp())))
            previous = row.id if own else None
        return dict(items=items[::-1])
    if action == "mute":
        await tg(functions.account.UpdateNotifySettingsRequest(
            peer=types.InputNotifyPeer(peer), settings=types.InputPeerNotifySettings(
                mute_until=datetime.fromtimestamp(2147483647, timezone.utc), silent=True)))
    elif action == "archive":
        await tg(functions.folders.EditPeerFoldersRequest([types.InputFolderPeer(peer, 1)]))
    elif action == "check":
        random_id = number(data["random"], 1, 2**63-1)
        check(s.get("last_probe", 0) < time.time()-30)
        await authorize()
        s["last_probe"] = time.time()
        ops.e.save()
        response = await tg(functions.messages.SendMessageRequest(peer=peer, message="/start",
                            random_id=random_id, no_webpage=True, silent=True))
        mid = getattr(response, "id", 0) or next((u.id for u in getattr(response,"updates",[])
              if isinstance(u, types.UpdateMessageID) and u.random_id == random_id), 0)
        check(mid, "unknown")
        sent[str(mid)] = 0
        ops.e.save()
        return {"mid":mid}
    elif action == "cleanup":
        ids = data["ids"]
        check(isinstance(ids,list) and 0 < len(ids) <= 2)
        known = {int(k) for k in sent} | set(sent.values())
        check(all(number(n) in known for n in ids))
        await authorize()
        await tg(functions.messages.DeleteMessagesRequest(id=ids, revoke=True))
        for key in list(sent):
            if int(key) in ids:
                sent.pop(key, None)
        ops.e.save()
    else:
        raise Refused()
    return {"ok":True}


async def verify(ops, data, authorize):
    """Only act on a current in-group reply addressed to our own identity.
    Buttons with passwords, external URLs, bot chats and arbitrary callbacks are not supported.
    """
    import hashlib
    import re
    from telegram_data import callback
    from telegram_ops import group_valid

    await ops.e.online()
    group = await ops.resolve(data["ref"])
    check(group_valid(group) and not getattr(group,"send_paid_messages_stars",0))
    item = await ops.tg.get_messages(group,ids=number(data["message"]))
    check(isinstance(item,types.Message) and item.peer_id.channel_id==group.id and
          item.sender_id == data["bot"] and not item.out and
          (item.message or "") == data["text"] and
          (int(item.edit_date.timestamp()) if item.edit_date else 0)==data["edited"])
    sender = item.sender or await item.get_sender()
    check(isinstance(sender, types.User) and sender.id==item.sender_id and sender.bot)
    me = await ops.e.identity(force=True)
    ledger = ops.e.state.get("jobs",{}).get(data.get("comment"),{})
    mine = ledger.get("status") == "sent" and ledger.get("group")==group.id and (
        getattr(item.reply_to,"reply_to_msg_id",None) == ledger.get("mid"))
    me_tagged = (me.username and re.search(r"(?<!\w)@"+re.escape(me.username)+r"(?!\w)",item.message or "",re.I))
    mentioned = any(isinstance(ent,types.MessageEntityMentionName) and ent.user_id==me.id or
                    isinstance(ent,types.MessageEntityTextUrl) and ent.url=="tg://user?id="+str(me.id)
                    for ent in item.entities or [])
    check(mine or mentioned or me_tagged)
    buttons = [btn for row in getattr(item.reply_markup,"rows",[]) for btn in row.buttons]
    peer = types.InputPeerChannel(group.id,group.access_hash)
    if data["action"] == "callback":
        index = number(data["index"],0,11)
        check(index<len(buttons)<=12)
        raw = callback(buttons[index])
        check(raw and hashlib.sha256(raw).hexdigest()==data["marker"])
        req = functions.messages.GetBotCallbackAnswerRequest(peer=peer,msg_id=item.id,data=raw)
    else:
        answer = data["reply"]
        check(data["action"] == "text" and not buttons and isinstance(answer,str) and
              0<len(answer.strip())<=200 and answer==answer.strip() and not answer.startswith("/")
              and not re.search(r"[\x00-\x1f]|https?://|t\.me/|tg://",answer,re.I))
        req = functions.messages.SendMessageRequest(peer=peer,message=answer,random_id=number(data["random"],1,2**63-1),
                no_webpage=True,send_as=types.InputPeerSelf(),reply_to=types.InputReplyToMessage(item.id))
    key = f"{group.id}:{item.id}:{data['edited']}"
    sent = ops.e.state.setdefault("group_checks",{})
    check(key not in sent,"unknown")
    await authorize()
    sent[key] = int(time.time())
    ops.e.save()
    try:
        await ops.tg(req)
    except Exception as exc:
        from telethon import errors
        if isinstance(exc,(errors.FloodWaitError,errors.SlowModeWaitError)):
            sent.pop(key,None)
            ops.e.save()
        raise
    return {"ok":True}
