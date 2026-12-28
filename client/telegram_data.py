"""Explicit DTOs. Never serialize a TL object, session, credential, exception or path."""
import hashlib
import re

from telethon import types, utils


def user(me):
    return dict(id=me.id, name=utils.get_display_name(me)[:255],
                username=me.username or "", premium=bool(me.premium))


def rights(item):
    if not item:
        return None
    result = {name:bool(getattr(item, name, False))
              for name in ("view_messages", "send_messages", "send_plain")}
    until = getattr(item, "until_date", None)
    result["until"] = int(until.timestamp()) if until else 0
    return result


def channel(item):
    if isinstance(item, types.ChannelForbidden):
        return dict(id=item.id, title=item.title, forbidden=True)
    result = {name:bool(getattr(item, name, False)) for name in
              ("broadcast", "megagroup", "creator", "left", "join_to_send", "join_request",
               "verified", "restricted", "noforwards", "scam", "fake", "admin_rights", "min")}
    result.update(id=item.id, username=item.username or next((n.username for n in
                   (getattr(item, "usernames", None) or []) if n.active), ""), title=item.title,
                  banned_rights=rights(item.banned_rights),
                  default_banned_rights=rights(item.default_banned_rights),
                  participants_count=getattr(item, "participants_count", None),
                  stars=getattr(item, "send_paid_messages_stars", 0) or 0)
    return result


def full(info):
    linked = getattr(info, "linked_chat_id", None)
    return dict(linked_chat_id=linked, about=(info.about or "")[:4096],
                can_view_stats=bool(getattr(info, "can_view_stats", False)),
                participants_count=getattr(info, "participants_count", None),
                stats_dc=getattr(info, "stats_dc", None),
                send_paid_messages_stars=getattr(info, "send_paid_messages_stars", 0) or 0)


def dimensions(sizes):
    result = []
    for size in sizes or []:
        if not getattr(size, "w", None) or not getattr(size, "h", None):
            continue
        result.append([size.type, size.w, size.h, getattr(size, "size", None)
                       or max(getattr(size, "sizes", []) or [0])])
    return result


def callback(button):
    value = getattr(button, "type", button)
    if (type(value).__name__ in ("KeyboardButtonCallback","InlineButtonTypeCallback")
            and not getattr(value,"requires_password",False) and isinstance(getattr(value,"data",None),bytes)):
        return value.data
    return None


def message(item):
    """Public posts, replies and explicitly matched discussion service messages."""
    if not isinstance(item, types.Message) or not isinstance(item.peer_id, types.PeerChannel):
        return None
    fwd = item.fwd_from
    header = item.reply_to
    reply = getattr(header, "reply_to_msg_id", None)
    replies = item.replies
    sender = getattr(item, "sender", None)
    result = dict(id=item.id, chat=item.peer_id.channel_id, date=int(item.date.timestamp()),
                  text=item.message or "", grouped_id=item.grouped_id, post=bool(item.post),
                  views=item.views, forwards=item.forwards, out=bool(item.out),
                  author=item.sender_id, bot=bool(getattr(sender, "bot", False)),
                  via_bot=bool(item.via_bot_id), fwd=bool(fwd),
                  source=getattr(getattr(fwd, "from_id", None), "channel_id", 0),
                  source_post=getattr(fwd, "channel_post", None), reply=reply,
                  top=getattr(header, "reply_to_top_id", None),
                  reply_peer=getattr(getattr(header, "reply_to_peer_id", None), "channel_id", None),
                  comments=bool(replies and replies.comments),
                  count=getattr(replies, "replies", 0), group=getattr(replies, "channel_id", None))
    if sender and header and not item.post:
        # Contact names may be private address-book labels. Never send them.
        name = "" if getattr(sender,"contact",False) else utils.get_display_name(sender)
        result["display"] = (name or ("@"+sender.username if getattr(sender,"username",None) else ""))[:160]
        result["has_photo"] = isinstance(getattr(sender,"photo",None),(types.UserProfilePhoto,types.ChatPhoto))
    if result["bot"]:
        result["mentions"] = []
        for ent in item.entities or []:
            if isinstance(ent, types.MessageEntityMentionName):
                result["mentions"].append([ent.offset,ent.length,ent.user_id])
            if isinstance(ent, types.MessageEntityTextUrl):
                target = re.fullmatch(r"tg://user\?id=(\d+)",ent.url)
                if target:
                    result["mentions"].append([ent.offset,ent.length,int(target[1])])
        result["edited"] = int(item.edit_date.timestamp()) if item.edit_date else 0
    if item.photo:
        result["photo"] = dimensions(item.photo.sizes)
    if item.document:
        doc = item.document
        video = next((a for a in doc.attributes if isinstance(a, types.DocumentAttributeVideo)), None)
        result["document"] = dict(size=doc.size, mime=doc.mime_type or "",
                                  thumbs=dimensions(doc.thumbs),
                                  video=[video.duration, video.w, video.h, bool(video.round_message)] if video else None)
    if item.reactions:
        result["reactions"] = sum(r.count for r in item.reactions.results)
    if item.reply_markup and result["bot"]:
        # Callback payloads, tokens, login links and URLs stay on the PC.
        result["buttons"] = []
        for row in getattr(item.reply_markup, "rows", [])[:13]:
            buttons = []
            for b in row.buttons[:13]:
                raw = callback(b)
                buttons.append([getattr(b,"text","")[:161],
                                hashlib.sha256(raw).hexdigest() if raw is not None else ""])
            result["buttons"].append(buttons)
    return result


def receipt(result, random_id, group, body, reply):
    updates = list(getattr(result, "updates", None) or [])
    if isinstance(result, types.UpdateShort):
        updates.append(result.update)
    mapped = {u.id for u in updates if isinstance(u, types.UpdateMessageID)
              and u.random_id == random_id and u.id > 0}
    if len(mapped) == 1:
        return mapped.pop()
    if isinstance(result, types.UpdateShortSentMessage) and result.id > 0:
        return result.id
    candidates = set()
    for update in updates:
        if isinstance(update, (types.UpdateNewChannelMessage, types.UpdateNewMessage)):
            m = update.message
            if (getattr(m, "out", False) and getattr(m.peer_id, "channel_id", None) == group
                    and m.message == body and m.id > 0
                    and getattr(m.reply_to, "reply_to_msg_id", None) == reply):
                candidates.add(m.id)
    return candidates.pop() if not mapped and len(candidates) == 1 else 0
