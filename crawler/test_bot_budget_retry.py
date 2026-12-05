import asyncio,unittest
from unittest.mock import AsyncMock,patch
import bot_resource_report,bot_source_report,bot_bootstrap_report,bot_candidates_client,upload_budget
class Conn:
 def __init__(self): self.writes=[]
 async def fetchval(self,*args): return None
 async def execute(self,sql,*args): self.writes.append((sql,args))
class Pool:
 def __init__(self): self.conn=Conn()
 def acquire(self): return self
 async def __aenter__(self): return self.conn
 async def __aexit__(self,*args): pass
class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_budget_exhaustion_persists_reset_retry_without_marking_success(self):
  for mod,key in ((bot_resource_report,'bot_resources_report_retry_after'),(bot_source_report,'bot_source_report_retry_after'),(bot_bootstrap_report,'bot_bootstrap_report_retry_after'),(bot_candidates_client,'bot_candidates_retry_after')):
   pool=Pool(); waits=[]
   async def sleep(delay):
    waits.append(delay)
    if len(waits)>1: raise asyncio.CancelledError()
   with self.subTest(module=mod.__name__),patch.object(mod,'report_once',AsyncMock(side_effect=upload_budget.Exhausted())),\
    patch.object(mod.asyncio,'sleep',side_effect=sleep),patch.object(mod.random,'uniform',return_value=0),\
    patch.object(mod.time,'time',return_value=86390):
    with self.assertRaises(asyncio.CancelledError): await mod.worker(pool,None,100,None)
   self.assertEqual(waits,[0,10])
   self.assertEqual(len(pool.conn.writes),1)
   self.assertIn(key,pool.conn.writes[0][0]); self.assertEqual(pool.conn.writes[0][1],('86400',))
if __name__=='__main__': unittest.main()
