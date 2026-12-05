import unittest
from unittest.mock import AsyncMock, patch
from pyrogram import raw
import bot_fetch


class Fetch(unittest.IsolatedAsyncioTestCase):
    async def test_scoped_search_uses_limiter_and_no_auto_sleep(self):
        client = AsyncMock()
        answer = type('Answer', (), {'count': 3})()
        client.invoke.return_value = answer
        calls = []
        async def limited(name, factory):
            calls.append(name)
            return await factory()
        chat = raw.types.InputPeerChannel(channel_id=99, access_hash=1)
        sender = raw.types.InputPeerUser(user_id=42, access_hash=2)
        with patch('pyrogram.utils.parse_messages', new=AsyncMock(return_value=['one'])):
            messages, count = await bot_fetch.search_page(client, limited, chat, sender, 101, max_date=1234)
        self.assertEqual((messages, count, calls), (['one'], 3, ['search_messages']))
        request = client.invoke.call_args.args[0]
        self.assertEqual((request.offset_id, request.max_date, request.limit, request.add_offset), (101, 1234, 100, 0))
        self.assertEqual((request.peer.channel_id, request.from_id.user_id), (99, 42))
        self.assertEqual(client.invoke.call_args.kwargs['sleep_threshold'], 0)

    async def test_bounds_refused_without_network(self):
        for before, limit in ((0, 100), (10, 101), (True, 1)):
            with self.assertRaises(ValueError):
                await bot_fetch.search_page(AsyncMock(), AsyncMock(), object(), object(), before, limit=limit)


if __name__ == '__main__':
    unittest.main()
