import time
import unittest
import upload_budget
from bot_work_client import claim,renew,release


class DB:
    def __init__(self): self.used=0
    def acquire(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def fetchval(self, query, amount, limit, is_bot, ceiling):
        if self.used+amount > min(limit,ceiling): return None
        self.used += amount
        return self.used


class Work(unittest.IsolatedAsyncioTestCase):
    async def test_claim_renew_release_and_charge(self):
        db=DB()
        async def post(path,payload):
            if path.endswith('/claim'):
                return {'status':'ok','lease':{'job_id':1,'token':'x'*30,'expires':int(time.time()+600)}}
            if path.endswith('/renew'):
                return {'status':'ok','updated':True,'expires':int(time.time()+700)}
            return {'status':'ok','updated':True,'expires':None}
        lease=await claim(db,post,10000,'uuid',42,-100,7)
        lease=await renew(db,post,10000,'uuid',lease)
        self.assertTrue(await release(db,post,10000,'uuid',lease))
        self.assertGreater(db.used,0)

    async def test_no_budget_never_claims(self):
        async def post(*args): raise AssertionError('unexpected request')
        with self.assertRaises(upload_budget.Exhausted):
            await claim(DB(),post,1,'uuid',42,-100,7)

    async def test_invalid_lease_fails_closed(self):
        async def post(*args): return {'status':'ok','lease':{'job_id':1,'token':'short','expires':1}}
        with self.assertRaises(ValueError): await claim(DB(),post,10000,'uuid',42,-100,7)


if __name__ == '__main__': unittest.main()
