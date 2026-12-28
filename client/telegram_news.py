"""One read of the signed-in user's Telegram News / For You feed.

This decoder does not open sessions, change the TL
registry, poll, mark anything read or enqueue work. TL reference:
telegramdesktop/tdesktop v7.5.3, Telegram/SourceFiles/mtproto/scheme/api.tl
"""
import re
import struct
from dataclasses import dataclass
from datetime import timezone

from telethon import errors, types
from telethon.extensions import BinaryReader
from telethon.tl.tlobject import TLRequest


class NewsFormatError(ValueError):
    """Safe to report without including Telegram response bytes."""


@dataclass
class NewsPage:
    items: list
    chats: list
    suggestions: int = 0


def _count(reader, maximum):
    if reader.read_int(signed=False) != 0x1CB5C415:
        raise NewsFormatError('vector_expected')
    count = reader.read_int()
    if not 0 <= count <= maximum:
        raise NewsFormatError('unexpected_vector_size')
    return count


class _NewsReader(BinaryReader):
    """Handle layer 237 extensions only inside this method's response."""

    def tgread_object(self):
        tag = self.read_int(signed=False)
        if tag == 0x7AD15240 and types.Channel.CONSTRUCTOR_ID == 0xD49F34C6:
            # Layer 229 reads the same prefix. in_news and forum_sidebar
            # are flag-only, pinned_msg_id is the only new serialized field.
            self.read_int()
            flags2 = self.read_int(signed=False)
            self.seek(-8)
            channel = types.Channel.from_reader(self)
            if flags2 & (1 << 22):
                self.read_int()
            return channel
        if tag == 0xDDB5AB75 and types.MessageReplyHeader.CONSTRUCTOR_ID == 0x1B97DD66:
            flags = self.read_int(signed=False)
            self.seek(-4)
            header = types.MessageReplyHeader.from_reader(self)
            if flags & (1 << 14):  # quote_rich:Vector<RichText>
                for _ in range(_count(self, 4096)):
                    self.tgread_object()
            return header
        self.seek(-4)
        return super().tgread_object()


class GetForYouRequest(TLRequest):
    """Telethon 1.45 does not yet implement feed.getForYou."""
    CONSTRUCTOR_ID = 0x33B8E5EB

    def __init__(self, limit=10):
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError('Use a page size between 1 and 20')
        self.limit = limit

    def _bytes(self):
        # No query, no forced refresh.
        return struct.pack('<IIi', self.CONSTRUCTOR_ID, 0, self.limit)

    def to_dict(self):
        return {'_': 'feed.getForYou', 'limit': self.limit}

    @staticmethod
    def read_result(reader):
        try:
            return GetForYouRequest._decode(_NewsReader(reader.read()))
        except errors.TypeNotFoundError as exc:
            # Telethon's original error includes the raw response.
            raise NewsFormatError(f'unknown_constructor_{exc.invalid_constructor_id:08x}') from None
        except (struct.error, BufferError, EOFError, UnicodeError):
            raise NewsFormatError('malformed_feed') from None

    @staticmethod
    def _decode(reader):
        result = reader.read_int(signed=False)
        if result != 0xBEA16EBD:
            raise NewsFormatError(f'unexpected_result_{result:08x}')
        flags = reader.read_int(signed=False)
        if flags & ~1:
            raise NewsFormatError('unknown_feed_flags')
        groups = []
        suggestions = 0
        for _ in range(_count(reader, 256)):
            tag = reader.read_int(signed=False)
            if tag == 0x7E73B3A5:
                groups.append([reader.tgread_object()])
            elif tag == 0x652F4C71:
                groups.append([reader.tgread_object() for _ in range(_count(reader, 100))])
            elif tag == 0x6BE7187B:
                suggestions += 1
            else:
                raise NewsFormatError(f'unexpected_item_{tag:08x}')
        chats = [reader.tgread_object() for _ in range(_count(reader, 4096))]
        for _ in range(_count(reader, 4096)):
            reader.tgread_object()  # users are not part of a post preview
        if flags & 1:
            reader.read_long()  # recommendation_id, not needed for a read
        if reader.tell_position() != len(reader.stream):
            raise NewsFormatError('unexpected_trailing_data')
        return NewsPage(groups, chats, suggestions)


def verify_reader(me, expected_id):
    if not isinstance(me, types.User) or me.id != expected_id or not me.is_self or me.bot or me.deleted:
        raise PermissionError('wrong_telegram_identity')
    if not me.premium:
        raise PermissionError('premium_required')


def public_groups(page):
    """One record per public broadcast post or album, in Telegram rank order."""
    public = {c.id: c for c in page.chats if isinstance(c, types.Channel)
              and c.broadcast and not c.restricted and not c.noforwards
              and re.fullmatch('[a-zA-Z0-9_]{1,32}', c.username or '')}
    seen = set()
    for group in page.items:
        parts = [m for m in group if isinstance(m, types.Message) and m.post
                 and isinstance(m.peer_id, types.PeerChannel) and m.id > 0 and m.date]
        if not parts or len(parts) != len(group) or any(m.noforwards or m.restriction_reason for m in parts):
            continue
        cid = parts[0].peer_id.channel_id
        if cid not in public or any(m.peer_id.channel_id != cid for m in parts):
            continue
        ids = {(cid, m.id) for m in parts}
        if seen.intersection(ids):
            continue
        seen.update(ids)
        primary = next((m for m in parts if m.replies and m.replies.comments), parts[0])
        yield public[cid], primary, parts


def public_posts(page, limit):
    posts = []
    for channel, primary, parts in public_groups(page):
        cid = channel.id
        posts.append({
            'channel_id': cid, 'username': channel.username, 'channel': channel.title,
            'post_id': primary.id, 'message_ids': [m.id for m in parts],
            'url': f'https://t.me/{channel.username}/{primary.id}',
            'date': primary.date.astimezone(timezone.utc).isoformat(),
            'text': next((m.message for m in parts if m.message), ''),
            'has_media': any(m.media is not None for m in parts),
            'comments': bool(primary.replies and primary.replies.comments),
            'replies': primary.replies.replies if primary.replies and primary.replies.comments else None,
        })
        if len(posts) >= limit:
            break
    return posts


async def fetch_for_you(invoke, me, expected_id, *, limit=10):
    """The caller supplies an account-bound transport and its verified self."""
    verify_reader(me, expected_id)
    page = await invoke(GetForYouRequest(limit))
    return {
        'source': 'feed.getForYou',
        'items': len(page.items) + page.suggestions,
        'interest_cards': page.suggestions,
        'posts': public_posts(page, limit),
    }
