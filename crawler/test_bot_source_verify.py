import unittest
from types import SimpleNamespace
from bot_source_verify import validate_task,verify_once


TASK={'candidate_id':1,'alias':'newbot','start':'abc','source_bot_id':42,'target_bot_id':77,
      'chat_id':-100,'sender_id':7,'message_id':9,'chat_username':'publicgroup','sender_username':'senderbot'}


class DB:
    def __init__(self): self.used=0; self.outbox=[]
    def acquire(self): return self
    def transaction(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def fetchval(self,query,*args):
        if 'SELECT value FROM config' in query: return None
        if 'SELECT 1 FROM bot_index_public_sources' in query: return 1
        if 'INSERT INTO federation_upload_budget' in query:
            amount,limit,is_bot,ceiling=args
            if self.used+amount>min(limit,ceiling): return None
            self.used+=amount; return self.used
        raise AssertionError(query)
    async def fetch(self,query,*args):
        if 'FROM bot_index_bots WHERE' in query: return [{'bot_id':42}]
        if 'FROM bot_source_observation_outbox' in query: return self.outbox
        raise AssertionError(query)
    async def execute(self,query,*args): pass
    async def executemany(self,query,values):
        if 'INSERT INTO bot_source_observation_outbox' in query:
            self.outbox.extend(dict(zip(('alias','start_payload','source_bot_id','target_bot_id','chat_id','sender_id','message_id','title'),v)) for v in values)
        elif 'DELETE FROM bot_source_observation_outbox' in query: self.outbox=[]
        else: raise AssertionError(query)


class Client:
    def __init__(self,target=77): self.target=target
    async def get_users(self,name): return SimpleNamespace(id=self.target,is_bot=True)
    async def get_messages(self,chat,ids):
        entity=SimpleNamespace(type='text_link',offset=0,length=5,url='https://t.me/newbot?start=abc')
        return [SimpleNamespace(id=9,chat=SimpleNamespace(id=-100),from_user=SimpleNamespace(id=7),text='Title',entities=[entity])]


async def limited(method,call,**kwargs): return await call()
async def resolve(*args): return object(),object()


class Verification(unittest.IsolatedAsyncioTestCase):
    def test_invalid_source_task(self):
        with self.assertRaises(ValueError): validate_task(dict(TASK,chat_id=100))

    async def test_exact_link_and_identity_are_observed(self):
        db=DB(); sent=[]
        async def post(path,payload):
            sent.append((path,payload))
            if path.endswith('verification-tasks'): return {'status':'ok','tasks':[TASK]}
            return {'status':'ok','count':len(payload['entries'])}
        self.assertEqual(await verify_once(db,Client(),limited,post,10000,'uuid',resolve=resolve),1)
        self.assertEqual(sent[-1][1]['target_bot_ids'],[77])
        self.assertEqual(db.outbox,[])

    async def test_reassigned_alias_is_skipped(self):
        db=DB(); calls=[]
        async def post(path,payload): calls.append(path); return {'status':'ok','tasks':[TASK]}
        self.assertEqual(await verify_once(db,Client(target=78),limited,post,10000,'uuid',resolve=resolve),0)
        self.assertEqual(len(calls),1)


if __name__=='__main__': unittest.main()
