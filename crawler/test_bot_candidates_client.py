import upload_budget
import unittest
from bot_candidates_client import report_once


class DB:
    def __init__(self):
        self.pending = {'sotv', 'other_bot'}
        self.used = 0
    def acquire(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def fetch(self, sql, *args):
        return [{'alias': x} for x in sorted(self.pending)][:args[0]]
    async def fetchval(self, sql, amount, limit, is_bot, ceiling):
        if self.used + amount > min(limit,ceiling): return None
        self.used += amount
        return self.used
    async def execute(self, sql, *args):
        if "UPDATE bot_candidate_queue SET state='reported'" in sql:
            self.pending.difference_update(args[0])


class CandidateReporting(unittest.IsolatedAsyncioTestCase):
    async def test_partial_acknowledgement_retains_the_rest(self):
        db = DB()
        async def post(path, payload):
            self.assertEqual(set(payload), {'names'})
            return {'status':'ok', 'accepted':['sotv']}
        self.assertEqual(await report_once(db, post, 10000), 1)
        self.assertEqual(db.pending, {'other_bot'})
        self.assertGreater(db.used, 0)

    async def test_bad_ack_does_not_clear_anything(self):
        db = DB()
        async def post(path, payload): return {'status':'ok', 'accepted':['unrequested_bot']}
        with self.assertRaises(ValueError): await report_once(db, post, 10000)
        self.assertEqual(db.pending, {'sotv', 'other_bot'})

    async def test_exhaustion_does_not_post_or_clear(self):
        db = DB()
        async def post(path, payload): raise AssertionError('must not send')
        with self.assertRaises(upload_budget.Exhausted):
            await report_once(db, post, 1)
        self.assertEqual(db.pending, {'sotv', 'other_bot'})


if __name__ == '__main__': unittest.main()
