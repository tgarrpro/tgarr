import unittest
from types import SimpleNamespace
from bot_identity_health import verify_once


TASK={'bot_id':42,'health_version':0,'username':'examplebot'}


class DB:
    def __init__(self): self.used=0; self.outbox=[]
    def acquire(self): return self
    def transaction(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def fetchval(self,query,*args):
        if 'SELECT value FROM config' in query: return None
        if 'FROM bot_index_subscriptions' in query: return 1
        if 'INSERT INTO federation_upload_budget' in query:
            amount,limit,is_bot,ceiling=args
            if self.used+amount>min(limit,ceiling): return None
            self.used+=amount; return self.used
        raise AssertionError(query)
    async def fetch(self,query,*args):
        if 'FROM bot_index_bots WHERE' in query:
            assert 'sub.account_id' in query and args[-1]==1
            return [{'bot_id':42,'username':'examplebot'}]
        if 'FROM bot_identity_health_outbox' in query: return self.outbox
        raise AssertionError(query)
    async def execute(self,query,*args): pass
    async def executemany(self,query,values):
        if 'INSERT INTO bot_identity_health_outbox' in query:
            self.outbox.extend(dict(zip(('bot_id','health_version','verdict'),v)) for v in values)
        elif 'DELETE FROM bot_identity_health_outbox' in query: self.outbox=[]
        else: raise AssertionError(query)


class Client:
    def __init__(self,value): self.value=value
    async def get_users(self,key):
        if isinstance(self.value,Exception): raise self.value
        return self.value


async def limited(method,call,**kwargs): return await call()


class Health(unittest.IsolatedAsyncioTestCase):
    async def test_missing_account_never_requests_bot_health(self):
        async def fail(*args,**kwargs):self.fail('must not contact center')
        self.assertEqual(await verify_once(DB(),Client(None),limited,fail,10000,'uuid'),0)
    async def check(self,user):
        db=DB(); sent=[]
        async def post(path,payload):
            sent.append((path,payload))
            if path.endswith('health-tasks'): return {'status':'ok','tasks':[TASK]}
            return {'status':'ok','count':len(payload['entries'])}
        count=await verify_once(db,Client(user),limited,post,10000,'uuid',account=1)
        return count,sent

    async def test_access_failure_is_not_a_death_vote(self):
        count,sent=await self.check(OSError('unavailable'))
        self.assertEqual(count,0)
        self.assertEqual(len(sent),1)

    async def test_explicit_deleted_bot_is_reported(self):
        count,sent=await self.check(SimpleNamespace(id=42,is_deleted=True,is_bot=False))
        self.assertEqual(count,1)
        self.assertEqual(sent[-1][1]['entries'][0]['verdict'],'deactivated')

    async def test_live_bot_is_reported(self):
        count,sent=await self.check(SimpleNamespace(id=42,is_deleted=False,is_bot=True))
        self.assertEqual(count,1)
        self.assertEqual(sent[-1][1]['entries'][0]['verdict'],'alive')


if __name__=='__main__': unittest.main()
