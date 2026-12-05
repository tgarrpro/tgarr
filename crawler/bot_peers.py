"""Verify public source peers before allowing a sender-scoped scan."""
import re

_NAME = re.compile(r'^[a-z][a-z0-9_]{0,31}$')


async def resolve_source(client, limited_call, chat_id, chat_username, sender_id, sender_username):
    if (type(chat_id) is not int or not -(2**63) < chat_id < 0
            or type(sender_id) is not int or not 0 < sender_id < 2**63
            or not isinstance(chat_username, str) or not _NAME.fullmatch(chat_username)
            or not isinstance(sender_username, str) or not _NAME.fullmatch(sender_username)):
        raise ValueError('invalid public source')
    chat = await limited_call('resolveUsername', lambda: client.get_chat(chat_username), username=chat_username)
    sender = await limited_call('resolveUsername', lambda: client.get_users(sender_username), username=sender_username)
    chat_type = getattr(getattr(chat, 'type', None), 'name', getattr(chat, 'type', None))
    if (getattr(chat, 'id', None) != chat_id or not isinstance(chat_type, str)
            or chat_type.lower() not in ('group', 'supergroup')
            or getattr(sender, 'id', None) != sender_id or getattr(sender, 'is_bot', None) is not True):
        raise ValueError('public source identity changed')
    # Resolve by numeric ID after resolving names so access hashes stay local
    # to this authorised session and are never included in federation.
    chat_peer = await client.resolve_peer(chat_id)
    sender_peer = await client.resolve_peer(sender_id)
    return chat_peer, sender_peer
