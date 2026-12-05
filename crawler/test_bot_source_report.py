import unittest
from bot_source_report import report_once
import upload_budget


class DB:
    def __init__(self):
        self.used=0; self.marked=[]; self.deleted=[]
        self.rows=[{'alias':'newbot','start_payload':'abc','source_bot_id':42,'chat_id':-100,
                    'sender_id':7,'message_id':9,'title':'Episode','bot_generation':1,'source_generation':1}]
    def acquire(self): return self
    def transaction(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def fetchval(self,query,*args):
        if "key='instance_uuid'" in query: return 'uuid'
        if "key='bot_source_presence_retry_after'" in query: return None
        if 'FROM bot_index_bots' in query or 'FROM bot_index_public_sources' in query: return 1
        if 'SELECT reserved_bytes' in query: return self.used or None
        if 'INSERT INTO federation_upload_budget' in query:
            amount,limit,is_bot,ceiling=args
            if self.used+amount>min(limit,ceiling): return None
            self.used+=amount; return self.used
        raise AssertionError(query)
    async def fetchrow(self,query,*args): return {'reserved_bytes':self.used,'bot_reserved_bytes':self.used}
    async def fetch(self,query,*args): return [] if self.marked else self.rows
    async def execute(self,query,*args):
        if 'UPDATE bot_index_pending_links SET central_reported_at' in query: self.marked.append(args)
        elif 'DELETE FROM bot_index_pending_links WHERE alias' in query: self.deleted.append(args)
    async def executemany(self,query,values):
        if 'UPDATE bot_index_pending_links' in query: self.marked.extend(values)
        elif 'DELETE FROM bot_index_pending_links' in query: self.deleted.extend(values)
        else: raise AssertionError(query)


class Report(unittest.IsolatedAsyncioTestCase):
    async def test_new_evidence_is_reported_and_acknowledged(self):
        db=DB(); calls=[]
        async def post(path,payload):
            calls.append(path)
            return {'status':'ok','count':1,('present' if path.endswith('/presence') else 'accepted'):
                    ('AA==' if path.endswith('/presence') else 'AQ==')}
        self.assertEqual(await report_once(db,post,10000),1)
        self.assertEqual(calls,['/api/v1/bots/source-candidates/presence','/api/v1/bots/source-candidates'])
        self.assertEqual(db.marked,[('newbot','abc',-100,7,9)])
        self.assertGreater(db.used,0)

    async def test_no_budget_keeps_evidence_pending(self):
        db=DB()
        async def post(*args): raise AssertionError('unexpected request')
        with self.assertRaises(upload_budget.Exhausted): await report_once(db,post,1)
        self.assertEqual(db.marked,[])

    async def test_known_evidence_needs_no_full_upload(self):
        db=DB(); calls=[]
        async def post(path,payload):
            calls.append(path); return {'status':'ok','count':1,'present':'AQ=='}
        self.assertEqual(await report_once(db,post,10000),1)
        self.assertEqual(calls,['/api/v1/bots/source-candidates/presence'])


if __name__=='__main__': unittest.main()
