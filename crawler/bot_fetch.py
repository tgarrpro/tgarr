"""One bounded Telegram group search page, without joining or downloading.

The caller resolves and validates peers, holds the source lease, selects date
windows, owns checkpoints and observes FloodWait through `limited_call`.
An empty page by itself is not proof that the entire source was traversed.
"""
MAX_PAGE = 100


async def search_page(client, limited_call, chat_peer, sender_peer, before_id, max_date=0, limit=100):
    from pyrogram import raw, utils
    if (type(before_id) is not int or not 0 < before_id < 2**31
            or type(max_date) is not int or not 0 <= max_date < 2**31
            or type(limit) is not int or not 1 <= limit <= MAX_PAGE):
        raise ValueError('invalid search page bounds')
    if chat_peer is None or sender_peer is None:
        raise ValueError('both source and sender must be resolved')
    request = raw.functions.messages.Search(
        peer=chat_peer, from_id=sender_peer, q='', filter=raw.types.InputMessagesFilterEmpty(),
        min_date=0, max_date=max_date, offset_id=before_id, add_offset=0,
        limit=limit, min_id=0, max_id=0, hash=0)
    answer = await limited_call('search_messages', lambda: client.invoke(request, sleep_threshold=0))
    messages = await utils.parse_messages(client, answer, replies=0)
    return messages, getattr(answer, 'count', None)
