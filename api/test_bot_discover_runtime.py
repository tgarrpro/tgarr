"""Render Discover with synthetic database results; no Telegram or network."""
import os
import unittest
from unittest.mock import AsyncMock, patch
os.environ.setdefault('DB_DSN', 'postgresql://unused')
import main


class DB:
    def acquire(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def fetch(self, sql, *args): return []
    async def fetchval(self, sql, *args): return 0


class Discover(unittest.IsolatedAsyncioTestCase):
    async def test_bot_appears_with_escaped_name_and_follow_button(self):
        bots = [{'bot_id': 42, 'username': 'example_bot', 'title': '<unsafe>', 'subscribed': False}]
        with patch.object(main, 'db_pool', DB()), patch.object(main, '_me_id', return_value=123), \
             patch.object(main, '_signed_in', return_value=True), \
             patch.object(main, '_is_nsfw_enabled', new=AsyncMock(return_value=False)), \
             patch.object(main.bot_catalog, 'list_bots', new=AsyncMock(return_value=bots)), \
             patch.object(main, '_layout', side_effect=lambda title, path, body: body), \
             patch.object(main, '_avatar', return_value=''):
            body = (await main.page_discover()).body.decode()
        self.assertIn('&lt;unsafe&gt;', body)
        self.assertNotIn('<unsafe>', body)
        self.assertIn('data-id="42"', body)
        self.assertIn('/api/bots/', body)

    async def test_signed_out_bot_has_no_follow_button(self):
        bots = [{'bot_id': 42, 'username': 'example_bot', 'title': 'Example', 'subscribed': False}]
        with patch.object(main, 'db_pool', DB()), patch.object(main, '_me_id', return_value=None), \
             patch.object(main, '_signed_in', return_value=False), \
             patch.object(main, '_is_nsfw_enabled', new=AsyncMock(return_value=False)), \
             patch.object(main.bot_catalog, 'list_bots', new=AsyncMock(return_value=bots)), \
             patch.object(main, '_layout', side_effect=lambda title, path, body: body), \
             patch.object(main, '_avatar', return_value=''):
            body = (await main.page_discover()).body.decode()
        self.assertNotIn('data-id="42"', body)

    async def test_search_does_not_show_unrelated_bots(self):
        bots, db = [], DB()
        with patch.object(main, 'db_pool', db), patch.object(main, '_me_id', return_value=123), \
             patch.object(main, '_signed_in', return_value=True), \
             patch.object(main, '_is_nsfw_enabled', new=AsyncMock(return_value=False)), \
             patch.object(main.bot_catalog, 'list_bots', new=AsyncMock(return_value=bots)) as lookup, \
             patch.object(main, '_layout', side_effect=lambda title, path, body: body), \
             patch.object(main, '_avatar', return_value=''):
            body = (await main.page_discover(q='different')).body.decode()
        self.assertNotIn('data-id="42"', body)
        lookup.assert_awaited_once_with(db, 123, limit=51, offset=0, q='different',
                                        audience='sfw', adult_regex=main.ADULT_TITLE_RX)

    async def test_pagination_is_offered_for_more_than_fifty_bots(self):
        bots = [{'bot_id': n, 'username': 'bot' + str(n), 'title': 'Bot', 'subscribed': False} for n in range(1,52)]
        with patch.object(main, 'db_pool', DB()), patch.object(main, '_me_id', return_value=123), \
             patch.object(main, '_signed_in', return_value=True), \
             patch.object(main, '_is_nsfw_enabled', new=AsyncMock(return_value=False)), \
             patch.object(main.bot_catalog, 'list_bots', new=AsyncMock(return_value=bots)), \
             patch.object(main, '_layout', side_effect=lambda title, path, body: body), \
             patch.object(main, '_avatar', return_value=''):
            body = (await main.page_discover()).body.decode()
        self.assertIn('bot_offset=50', body)
        self.assertIn('data-id="50"', body)
        self.assertNotIn('data-id="51"', body)


if __name__ == '__main__': unittest.main()
