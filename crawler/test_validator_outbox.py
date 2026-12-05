import unittest
import json
from validator_outbox import flush


class DB:
    def __init__(self): self.payload = '{"value":1}'; self.used = 0; self.deferred = []
    def acquire(self): return self
    def transaction(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def fetchval(self, query, *args):
        if 'SELECT payload' in query: return self.payload
        if 'INSERT INTO federation_upload_budget' in query:
            amount, limit, is_bot, ceiling = args
            if self.used + amount > min(limit,ceiling): return None
            self.used += amount
            return self.used
        raise AssertionError(query)
    async def fetchrow(self, query, *args): return None
    async def execute(self, query, *args):
        if 'DELETE FROM federation_validator_outbox' in query: self.payload = None
        if 'UPDATE federation_validator_outbox SET payload' in query: self.payload = args[0]
        if 'INSERT INTO federation_validator_deferred' in query: self.deferred.append(json.loads(args[1]))


class Outbox(unittest.IsolatedAsyncioTestCase):
    async def test_success_and_budget(self):
        db = DB()
        async def post(body): return {'status':'ok','accepted':0,'rejected':0}
        self.assertEqual(await flush(db, 1, post), 'budget')
        self.assertIsNotNone(db.payload)
        self.assertEqual(await flush(db, 1000, post), 'sent')
        self.assertIsNone(db.payload)
        self.assertEqual(await flush(db, 1000, post), 'empty')

    async def test_failure_keeps_batch_and_charges_attempt(self):
        db = DB()
        async def post(body): raise OSError('network')
        with self.assertRaises(OSError): await flush(db, 1000, post)
        self.assertIsNotNone(db.payload)
        self.assertGreater(db.used, 0)

    async def test_single_rejection_is_deferred(self):
        db = DB()
        db.payload = '{"channels":[{"username":"test"}]}'
        async def post(body): return {'status':'ok','accepted':0,'rejected':1}
        self.assertEqual(await flush(db, 1000, post), 'sent')
        self.assertIsNone(db.payload)
        self.assertEqual(db.deferred[0]['channels'], [{'username':'test'}])

    async def test_partial_batch_splits_and_keeps_all_channels(self):
        db = DB()
        db.payload = '{"channels":[{"username":"one"},{"username":"two"}]}'
        async def post(body): return {'status':'ok','accepted':1,'rejected':1}
        self.assertEqual(await flush(db, 1000, post), 'retry')
        batches = json.loads(db.payload)['batches']
        self.assertEqual([b['channels'][0]['username'] for b in batches], ['one','two'])


if __name__ == '__main__': unittest.main()
