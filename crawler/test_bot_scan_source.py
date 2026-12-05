import unittest
from bot_scan_source import scan_one


class DB:
    def acquire(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def fetchrow(self, query, *args): return None


class Source(unittest.IsolatedAsyncioTestCase):
    async def test_unsubscribed_source_is_never_contacted(self):
        async def unexpected(*args, **kwargs): raise AssertionError('unexpected Telegram call')
        self.assertEqual(await scan_one(DB(),None,None,1,2,-100,3,resolve=unexpected,fetch=unexpected), 'unavailable')

    async def test_private_or_invalid_source_is_rejected(self):
        with self.assertRaises(ValueError):
            await scan_one(DB(),None,None,1,2,100,3)


if __name__ == '__main__': unittest.main()
