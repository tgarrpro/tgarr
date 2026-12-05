import unittest
import base64
from unittest.mock import patch
from bot_resource_report import acknowledgement, report_once, NotReady
import upload_budget


class DB:
    def __init__(self):
        self.used = 0
        self.marked = []
        self.deferred = []
        self.rows = [{'bot_id':42,'start_payload':'abc','chat_id':-100,'sender_id':7,'message_id':9,'title':'Title'},
                     {'bot_id':42,'start_payload':'def','chat_id':-100,'sender_id':7,'message_id':10,'title':'Title'}]
        for row in self.rows: row.update(bot_generation=1,source_generation=1)
    def acquire(self): return self
    def transaction(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def execute(self, query, *args):
        if 'UPDATE bot_index_origins SET central_reported_at' in query: self.marked.append(args)
    async def fetchval(self, query, *args):
        if "key='instance_uuid'" in query: return 'test'
        if "key='bot_resource_presence_retry_after'" in query: return None
        if 'FROM bot_index_bots b' in query or 'FROM bot_index_public_sources' in query: return 1
        if 'SELECT reserved_bytes' in query: return self.used or None
        if 'INSERT INTO federation_upload_budget' in query:
            amount, limit, is_bot, ceiling = args
            if self.used + amount > min(limit,ceiling): return None
            self.used += amount
            return self.used
        raise AssertionError(query)
    async def fetchrow(self,query,*args): return {'reserved_bytes':self.used,'bot_reserved_bytes':self.used}
    async def fetch(self, query, *args):
        rows=[r for r in self.rows if (r['bot_id'],r['start_payload'],r['chat_id'],r['sender_id'],r['message_id']) not in self.marked+self.deferred]
        return rows[:args[0]] if args and type(args[0]) is int else rows
    async def executemany(self, query, values): self.deferred.extend(values)


class Reports(unittest.IsolatedAsyncioTestCase):
    def test_reject_malformed_bitmap(self):
        for result in [{'status':'ok','count':2,'accepted':'/w=='},
                       {'status':'ok','count':1,'accepted':'AA=='},
                       {'status':'ok','count':2,'accepted':'***'}]:
            with self.assertRaises(ValueError): acknowledgement(result, 2)

    async def test_only_acknowledged_rows_are_marked(self):
        db = DB()
        async def post(path, payload):
            if path.endswith('/presence'):
                return {'status':'ok','count':2,'present':'AA=='}
            self.assertEqual(path, '/api/v1/bots/resource-candidates')
            return {'status':'ok','count':2,'accepted':'AQ=='}
        self.assertEqual(await report_once(db,post,10000), 1)
        self.assertEqual(db.marked, [(42,'abc',-100,7,9)])
        self.assertGreater(db.used, 0)

    async def test_known_locations_are_not_uploaded_again(self):
        db = DB()
        calls = []
        async def post(path, payload):
            calls.append(path)
            return {'status':'ok','count':2,'present':'Aw=='}
        async def fetch(query, *args):
            return [] if db.marked else db.rows
        db.fetch = fetch
        self.assertEqual(await report_once(db,post,10000), 2)
        self.assertEqual(calls, ['/api/v1/bots/resource-candidates/presence'])
        self.assertEqual(len(db.marked), 2)

    async def test_no_budget_does_not_send(self):
        db = DB()
        async def post(*args): raise AssertionError('unexpected request')
        with self.assertRaises(upload_budget.Exhausted):
            await report_once(db,post,1)
        self.assertEqual(db.marked, [])

    async def test_large_backlog_is_paced_and_respects_shared_budget(self):
        db=DB()
        db.rows=[{'bot_id':42,'start_payload':'p'+str(i),'chat_id':-100,'sender_id':7,'message_id':i+1,
                  'title':'Title','bot_generation':1,'source_generation':1} for i in range(650)]
        waits=[]
        async def sleep(delay): waits.append(delay)
        async def post(path,payload):
            count=len(payload.get('keys',payload.get('entries',[])))
            flags=0 if path.endswith('/presence') else (1<<count)-1
            encoded=base64.b64encode(flags.to_bytes((count+7)//8,'little')).decode()
            return {'status':'ok','count':count,('present' if path.endswith('/presence') else 'accepted'):encoded}
        with patch('bot_resource_report.asyncio.sleep',new=sleep):
            self.assertEqual(await report_once(db,post,1000000),650)
        self.assertEqual(len(waits),1)
        self.assertGreaterEqual(waits[0],60)


if __name__ == '__main__': unittest.main()
