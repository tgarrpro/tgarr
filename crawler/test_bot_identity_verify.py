import unittest
from types import SimpleNamespace
from bot_identity_verify import verify_once


class DB:
    def __init__(self): self.used=0; self.outbox=[]; self.cursor=None
    def acquire(self): return self
    def transaction(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def fetchval(self,query,*args):
        if "key='bot_identity_verify_cursor'" in query: return self.cursor
        if 'INSERT INTO federation_upload_budget' in query:
            amount,limit,is_bot,ceiling=args
            if self.used+amount>min(limit,ceiling): return None
            self.used+=amount
            return self.used
        raise AssertionError(query)
    async def fetch(self,query,*args): return self.outbox
    async def execute(self,query,*args):
        if "VALUES('bot_identity_verify_cursor'" in query: self.cursor=args[0]
    async def executemany(self,query,values):
        if 'INSERT INTO bot_identity_observation_outbox' in query:
            self.outbox.extend(dict(zip(('alias','bot_id','title'),v)) for v in values)
        elif 'DELETE FROM bot_identity_observation_outbox' in query: self.outbox=[]
        else: raise AssertionError(query)


class Client:
    def __init__(self,is_bot=True): self.is_bot=is_bot
    async def get_users(self,name): return SimpleNamespace(id=42,is_bot=self.is_bot,is_deleted=False,first_name='Example',last_name='Bot')


async def limited(method,call,**kwargs): return await call()


class Verification(unittest.IsolatedAsyncioTestCase):
    async def test_bot_identity_is_reported_without_messaging(self):
        db=DB(); sent=[]
        async def post(path,payload):
            sent.append((path,payload))
            if path.endswith('identity-tasks'): return {'status':'ok','aliases':['examplebot']}
            return {'status':'ok','count':len(payload['entries'])}
        self.assertEqual(await verify_once(db,Client(),limited,post,10000,'uuid'),1)
        self.assertEqual(sent[-1][1]['entries'],[{'alias':'examplebot','bot_id':42,'title':'Example Bot'}])
        self.assertEqual(db.outbox,[])
        self.assertEqual(db.cursor,'examplebot')

    async def test_non_bot_is_skipped(self):
        db=DB(); calls=[]
        async def post(path,payload):
            calls.append(path)
            return {'status':'ok','aliases':['examplebot']}
        self.assertEqual(await verify_once(db,Client(False),limited,post,10000,'uuid'),0)
        self.assertEqual(len(calls),1)


if __name__ == '__main__': unittest.main()
