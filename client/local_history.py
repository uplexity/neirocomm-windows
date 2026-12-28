"""Project Telegram dialog and Replies discovery into discussion-only records."""
from datetime import datetime, timezone
import time

from telethon import errors, types

from local_channels import public
from telegram_ops import check, number, channel_id, group_valid
import telegram_data as dto


def remember(ops, group):
    # Keep the input-peer access hash on the PC. This capability permits
    # self-authored comments and their forwarded roots only.
    if not group_valid(group) or getattr(group,"min",False) or not group.access_hash:
        return None
    records = ops.e.state.setdefault("analysis_groups",{})
    records[str(group.id)] = dict(value=group.access_hash,at=int(time.time()))
    return group.id


async def dialogs(ops):
    channels,groups,inbox = [],[],False
    async for d in ops.tg.iter_dialogs():
        obj = d.entity
        if public(obj):
            channels.append(dto.channel(ops.e.remember_channel(obj)))
        elif group_valid(obj) and getattr(obj,"has_link",False):
            if gid := remember(ops,obj):
                groups.append(gid)
        elif isinstance(obj,types.User) and (obj.username or "").lower()=="replies":
            inbox = True
    ops.e.save()
    return dict(channels=channels,groups=groups,replies=inbox)


async def replies(ops,data):
    # Never return notifications, message text, private user IDs or peer hashes.
    inbox = await ops.tg.get_entity("@replies")
    check(isinstance(inbox,types.User) and (inbox.username or "").lower()=="replies")
    offset = number(data["offset"],0)
    cutoff = number(data["since"],0,2**36)
    end = number(data["end"],cutoff,2**36)
    rows = await ops.tg.get_messages(inbox,limit=100,offset_id=offset,
              offset_date=None if offset else datetime.fromtimestamp(end+1,timezone.utc))
    groups,seen = [],set()
    for m in rows:
        if m.date.timestamp() < cutoff:
            offset = 0
            break
        offset = m.id
        target = getattr(m.reply_to,"reply_to_peer_id",None)
        if not isinstance(target,types.PeerChannel) or target.channel_id in seen:
            continue
        seen.add(target.channel_id)
        try:
            item = await ops.tg.get_entity(types.InputPeerChannelFromMessage(
                    peer=await ops.tg.get_input_entity(inbox),msg_id=m.id,channel_id=target.channel_id))
        except (errors.ChannelPrivateError, errors.ChannelInvalidError, errors.PeerIdInvalidError,
                errors.MsgIdInvalidError, ValueError):
            continue
        if gid := remember(ops,item):
            groups.append(gid)
    ops.e.save()
    return dict(groups=groups,offset=offset if len(rows)==100 else 0)


def peer(ops, ref):
    check(set(ref)=={"history"})
    gid = channel_id(ref["history"])
    item = ops.e.state.get("analysis_groups",{}).get(str(gid))
    check(item,"missing")
    return types.InputPeerChannel(gid,item["value"])


def forwarded(root, gid):
    return (isinstance(root,types.Message) and getattr(root.peer_id,"channel_id",None)==gid
            and isinstance(root.from_id,types.PeerChannel) and root.fwd_from
            and getattr(root.fwd_from.from_id,"channel_id",None)==root.from_id.channel_id
            and root.fwd_from.channel_post)


async def history(ops,data):
    group = peer(ops,data["ref"])
    offset = number(data["offset"],0)
    end = number(data["date"],0,2**36)
    rows = await ops.tg.get_messages(group,limit=100,offset_id=offset,from_user="me",
              offset_date=datetime.fromtimestamp(end,timezone.utc) if end and not offset else None)
    candidates = []
    for m in rows:
        if not isinstance(m,types.Message) or m.sender_id != ops.e.state["tid"] or not m.reply_to:
            continue
        root = m.reply_to.reply_to_msg_id
        if (root and m.reply_to.reply_to_top_id in (None,root)
                and getattr(m.reply_to.reply_to_peer_id,"channel_id",group.channel_id)==group.channel_id):
            candidates.append((m,root))
    ids = list(dict.fromkeys(root for _,root in candidates))
    roots = await ops.tg.get_messages(group,ids=ids) if ids else []
    confirmed = {r.id:r for r in roots if forwarded(r,group.channel_id)}
    result = []
    for msg,root in candidates:
        if root in confirmed:
            ops.history_roots.add((group.channel_id,root))
            result.append([dto.message(msg),dto.message(confirmed[root])])
    return dict(items=result,offset=rows[-1].id if len(rows)==100 else 0)
