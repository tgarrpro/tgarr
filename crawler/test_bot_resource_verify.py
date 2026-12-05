import unittest
from types import SimpleNamespace
from bot_resource_verify import validate_task, verify_once


TASK = {'candidate_id':1,'bot_id':42,'start':'abc','chat_id':-100,'sender_id':7,'message_id':9,
        'chat_username':'publicgroup','sender_username':'senderbot'}


class DB:
    def __init__(self): self.used=0; self.outbox=[]
    def acquire(self): return self
    def transaction(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def fetchval(self,query,*args):
        if "key='bot_verify_directory_cursor'" in query: return None
        if 'SELECT value FROM config WHERE key=$1' in query: return None
        if 'INSERT INTO federation_upload_budget' in query:
            amount,limit,is_bot,ceiling=args
            if self.used+amount>min(limit,ceiling): return None
            self.used+=amount
            return self.used
        raise AssertionError(query)
    async def fetch(self,query,*args):
        if 'FROM bot_index_bots WHERE' in query: return [{'bot_id':42}]
        if 'JOIN bot_index_bot_aliases' in query: return [{'bot_id':42,'alias':'examplebot'}]
        if 'FROM bot_resource_observation_outbox' in query: return self.outbox
        raise AssertionError(query)
    async def execute(self,query,*args): pass
    async def executemany(self,query,values):
        if 'INSERT INTO bot_resource_observation_outbox' in query:
            self.outbox.extend(dict(zip(('bot_id','start_payload','chat_id','sender_id','message_id','title','message_digest'),v)) for v in values)
        elif 'DELETE FROM bot_resource_observation_outbox' in query: self.outbox=[]
        else: raise AssertionError(query)


class Client:
    def __init__(self,sender=7): self.sender=sender
    async def get_messages(self,chat,ids):
        entity=SimpleNamespace(type='text_link',offset=0,length=5,url='https://t.me/examplebot?start=abc')
        return [SimpleNamespace(id=9,chat=SimpleNamespace(id=-100),from_user=SimpleNamespace(id=self.sender),
                                text='Title',entities=[entity])]


async def limited(method,call): return await call()
async def resolve(*args): return object(),object()


class Verification(unittest.IsolatedAsyncioTestCase):
    def test_task_validation(self):
        self.assertEqual(validate_task(TASK)[:5],(42,'abc',-100,7,9))
        with self.assertRaises(ValueError): validate_task(dict(TASK,chat_id=100))

    async def test_exact_public_message_is_observed(self):
        db=DB(); calls=[]
        async def post(path,payload):
            calls.append((path,payload))
            if path.endswith('verification-tasks'): return {'status':'ok','tasks':[TASK]}
            return {'status':'ok','count':len(payload['entries'])}
        self.assertEqual(await verify_once(db,Client(),limited,post,10000,'uuid',resolve=resolve),1)
        self.assertEqual(calls[-1][1]['entries'][0]['title'],'Title')
        self.assertEqual(len(calls[-1][1]['entries'][0]['message_digest']),64)
        self.assertEqual(db.outbox,[])

    async def test_different_sender_is_silently_skipped(self):
        db=DB(); calls=[]
        async def post(path,payload):
            calls.append(path)
            return {'status':'ok','tasks':[TASK]}
        self.assertEqual(await verify_once(db,Client(sender=8),limited,post,10000,'uuid',resolve=resolve),0)
        self.assertEqual(calls,['/api/v1/bots/resources/verification-tasks'])


if __name__ == '__main__': unittest.main()
