"""Windows-only Telegram access for the shared Channels screen."""
import re
import time

from telethon import errors, functions, types, utils


class LocalError(Exception):
    pass


class ChannelError(LocalError):
    def __init__(self, message, reason="missing"):
        super().__init__(message)
        self.reason = reason


def username(link):
    value = link.strip() if isinstance(link, str) else ""
    match = re.fullmatch(r"(?:@|(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/(?:s/)?)?"
                         r"([A-Za-z][A-Za-z0-9_]{3,32})(?:/\d+)?/?(?:[?#][^\s]*)?",
                         value, re.I | re.ASCII)
    if not match:
        raise ChannelError("Укажите публичный канал в формате t.me/channel или @username")
    return match[1].lower()


def public(entity):
    return (isinstance(entity, types.Channel) and entity.broadcast and entity.username
            and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,32}", entity.username))


def folder_contains(f, dialog, included, excluded):
    if dialog.id in excluded:
        return False
    if dialog.id in included:
        return True
    if not getattr(f, "broadcasts", False):
        return False
    if getattr(f, "exclude_archived", False) and dialog.archived:
        return False
    if getattr(f, "exclude_read", False) and dialog.unread_count == 0:
        return False
    mute = getattr(getattr(dialog.dialog, "notify_settings", None), "mute_until", None)
    return not (getattr(f, "exclude_muted", False) and mute and mute.timestamp() > time.time())


class ChannelClient:
    def init_channels(self):
        # Telethon entities and their access hashes never enter the sync protocol.
        self.entities = {}
        self.dialog_channels = {}
        self.avatars = {}
        self.choices = {}
        self.me = None
        self.identity_until = 0
        self.choices_until = 0
        self.next_poll = 0

    def remember_channel(self, entity):
        self.entities[entity.username.lower()] = (time.monotonic()+600, entity)
        return entity

    async def channel(self, name):
        name = username(name)
        cached = self.entities.get(name)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        try:
            entity = await self.tg.get_entity("@"+name)
        except (ValueError, errors.UsernameNotOccupiedError, errors.UsernameInvalidError):
            raise ChannelError("Канал не найден. Проверьте его адрес.") from None
        except (errors.ChannelPrivateError, errors.ChannelInvalidError):
            raise ChannelError("У этого аккаунта нет доступа к каналу.", "private") from None
        if not public(entity):
            raise ChannelError("Выберите публичный канал. Группы и личные профили не подходят.")
        return self.remember_channel(entity)

    async def folders(self):
        await self.online()
        filters = await self.tg(functions.messages.GetDialogFiltersRequest())
        dialogs = [d async for d in self.tg.iter_dialogs() if public(d.entity)]
        data, selected = [], {}
        for folder in filters.filters:
            if not hasattr(folder, "title"):
                continue
            included = {utils.get_peer_id(p) for p in
                        list(getattr(folder,"include_peers",[]) or []) + list(getattr(folder,"pinned_peers",[]) or [])}
            excluded = {utils.get_peer_id(p) for p in getattr(folder,"exclude_peers",[]) or []}
            entries = []
            for dialog in dialogs:
                if not folder_contains(folder, dialog, included, excluded):
                    continue
                e = self.remember_channel(dialog.entity)
                selected[e.username.lower()] = e
                entries.append(dict(title=e.title, username=e.username, id=e.id))
            data.append(dict(id=folder.id, title=getattr(folder.title,"text",str(folder.title)), channels=entries))
        self.dialog_channels = selected
        return data

    async def identity(self, *, force=False):
        await self.online()
        if force or not self.me or time.monotonic() >= self.identity_until:
            me = await self.tg.get_me()
            if not me or me.id != self.state["tid"] or me.bot or getattr(me, "deleted", False):
                raise LocalError("Проверьте подключение к этому Telegram.")
            self.me = me
            self.identity_until = time.monotonic()+300
        return self.me

    async def authors(self, force=False):
        me = await self.identity(force=force)
        if force or time.monotonic() >= self.choices_until:
            items = {"":me}
            if getattr(me,"premium",False):
                owned = await self.tg(functions.channels.GetAdminedPublicChannelsRequest())
                for channel in owned.chats:
                    if (isinstance(channel,types.Channel) and channel.broadcast and channel.creator
                            and (channel.username or any(u.active for u in channel.usernames or []))):
                        items[str(utils.get_peer_id(channel))] = channel
            self.choices = items
            self.choices_until = time.monotonic()+120
        return self.choices
