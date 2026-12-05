import unittest
from bot_sources import select


class Sources(unittest.TestCase):
    def test_rank_dedupe_and_cooldown(self):
        rows = [dict(bot_id=1, start='a', success_at=5), dict(bot_id=1, start='a', success_at=9),
                dict(bot_id=2, start='b', success_at=8), dict(bot_id=3, start='c', retry_after=11),
                dict(bot_id=4, start='d', success_at=7), dict(bot_id=5, start='e', success_at=6)]
        self.assertEqual([(r['bot_id'], r['start']) for r in select(rows, now=10)], [(1, 'a'), (2, 'b'), (4, 'd')])

    def test_account_local_cooldown(self):
        source = dict(bot_id=1, start='same', retry_after=11)
        self.assertEqual(select([source], now=10), [])
        self.assertEqual(len(select([dict(source, retry_after=0)], now=10)), 1)

    def test_bound_and_future_timestamp(self):
        self.assertEqual(select([dict(bot_id=1, start='a', success_at=float('nan'))], now=10), [])
        with self.assertRaises(ValueError): select([], now=10, limit=100)

    def test_confirmed_dead_is_never_selected(self):
        rows = [dict(bot_id=1, start='a', bot_status='dead'),
                dict(bot_id=2, start='b', resource_status='dead'),
                dict(bot_id=3, start='c', location_status='dead'),
                dict(bot_id=4, start='d', location_status='unknown'),
                dict(bot_id=5, start='e', location_status='live')]
        self.assertEqual([x['bot_id'] for x in select(rows, now=10)], [4, 5])


if __name__ == '__main__':
    unittest.main()
