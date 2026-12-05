import unittest
from types import SimpleNamespace
from bot_resource_health import verify_once


def task(location,msg,start):
    return {'location_id':location,'health_version':0,'bot_id':42,'start':start,'chat_id':-100,
            'sender_id':7,'message_id':msg,'chat_username':'publicgroup','sender_username':'senderbot'}


class DB:
    def __init__(self): self.used=0; self.outbox=[]
    def acquire(self): return self
    def transaction(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def fetchval(self,query,*args):
        if 'SELECT value FROM config' in query: return None
        if 'INSERT INTO federation_upload_budget' in query:
            amount,limit,is_bot,ceiling=args
            if self.used+amount>min(limit,ceiling): return None
            self.used+=amount; return self.used
        raise AssertionError(query)
    async def fetch(self,query,*args):
        if 'FROM bot_index_bots WHERE' in query:
            assert 'sub.account_id' in query and args[-1]==1
            return [{'bot_id':42}]
        if 'JOIN bot_index_bot_aliases' in query: return [{'bot_id':42,'alias':'examplebot'}]
        if 'FROM bot_resource_health_outbox' in query: return self.outbox
        raise AssertionError(query)
    async def execute(self,query,*args): pass
    async def executemany(self,query,values):
        if 'INSERT INTO bot_resource_health_outbox' in query:
            self.outbox.extend(dict(zip(('location_id','health_version','verdict','message_digest'),v)) for v in values)
        elif 'DELETE FROM bot_resource_health_outbox' in query: self.outbox=[]
        else: raise AssertionError(query)


class Client:
    def __init__(self,messages): self.messages=messages
    async def get_messages(self,chat,ids): return self.messages


async def limited(method,call): return await call()
async def resolve(*args): return object(),object()


class Health(unittest.IsolatedAsyncioTestCase):
    async def test_absent_message_needs_access_evidence(self):
        db=DB(); calls=[]
        async def post(path,payload):
            calls.append((path,payload))
            if path.endswith('health-tasks'): return {'status':'ok','tasks':[task(1,9,'abc')]}
            return {'status':'ok','count':len(payload['entries'])}
        empty=SimpleNamespace(id=9,empty=True)
        self.assertEqual(await verify_once(db,Client([empty]),limited,post,10000,'uuid',resolve=resolve,account=1),0)
        self.assertEqual(len(calls),1)

    async def test_present_and_deleted_location_are_reported_separately(self):
        db=DB(); calls=[]
        async def post(path,payload):
            calls.append((path,payload))
            if path.endswith('health-tasks'): return {'status':'ok','tasks':[task(1,9,'abc'),task(2,10,'def')]}
            return {'status':'ok','count':len(payload['entries'])}
        entity=SimpleNamespace(type='text_link',offset=0,length=5,url='https://t.me/examplebot?start=abc')
        live=SimpleNamespace(id=9,empty=False,chat=SimpleNamespace(id=-100),from_user=SimpleNamespace(id=7),text='Title',entities=[entity])
        empty=SimpleNamespace(id=10,empty=True)
        self.assertEqual(await verify_once(db,Client([live,empty]),limited,post,10000,'uuid',resolve=resolve,account=1),2)
        self.assertEqual([e['verdict'] for e in calls[-1][1]['entries']],['present','absent'])


if __name__=='__main__': unittest.main()
