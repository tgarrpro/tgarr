import unittest
from bot_pending_promotion import promote


class Conn:
    def transaction(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def fetch(self, query, limit):
        assert "b.verified" in query and "b.health='live'" in query
        return []


class Promotion(unittest.IsolatedAsyncioTestCase):
    async def test_empty_batch(self):
        self.assertEqual(await promote(Conn()), 0)

    async def test_batch_bound(self):
        with self.assertRaises(ValueError): await promote(Conn(), 501)


if __name__ == '__main__': unittest.main()
