import unittest
import asyncio
import time
from unittest.mock import AsyncMock,patch
import bot_scan_worker as worker

class Connection:
 saved_retry=None
 async def fetchval(self,query,*args):
  if 'instance_uuid' in query: return 'instance'
  if 'bot_scan_retry_after' in query:return None
  if 'SELECT EXISTS' in query or 'to_regclass' in query:return False
  raise AssertionError(query)
 async def fetchrow(self,query,*args):
  return {'bot_id':1,'chat_id':-2,'sender_id':3,'source_scope':'central'}
 async def execute(self,query,*args):
  if "INSERT INTO config" in query and args: Connection.saved_retry=int(args[0])
  return 'OK'
class Acquire:
 async def __aenter__(self): return Connection()
 async def __aexit__(self,*args): pass
class Pool:
 def acquire(self): return Acquire()
class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_idle_rechecks_local_schedule_without_a_one_hour_sleep(self):
  sleeper=AsyncMock(side_effect=[None,asyncio.CancelledError()])
  with patch.object(worker,'run_once',AsyncMock(return_value='idle')),\
   patch.object(worker.asyncio,'sleep',sleeper),patch.object(worker.random,'uniform',return_value=0):
   with self.assertRaises(asyncio.CancelledError):
    await worker.worker(Pool(),None,None,None,0,42,type('Log',(),{'info':lambda *args:None})())
  self.assertEqual(sleeper.await_args_list[1].args,(worker.CONTINUE_SECONDS,))

 async def test_transient_failure_does_not_pause_all_sources_for_a_day(self):
  Connection.saved_retry=None
  with patch.object(worker,'run_once',AsyncMock(side_effect=TimeoutError())),\
   patch.object(worker.asyncio,'sleep',AsyncMock(side_effect=[None,asyncio.CancelledError()])),\
   patch.object(worker.random,'uniform',return_value=0):
   with self.assertRaises(asyncio.CancelledError):
    await worker.worker(Pool(),None,None,None,0,42,type('Log',(),{'info':lambda *args:None})())
  self.assertIsNotNone(Connection.saved_retry)
  self.assertGreaterEqual(Connection.saved_retry,int(time.time())+3598)
  self.assertLessEqual(Connection.saved_retry,int(time.time())+3600)

 async def test_completion_only_after_evidence_acknowledged(self):
  for pending,expected in ((True,'partial'),(False,'complete')):
   lease=object(); finish=AsyncMock(return_value=True)
   with self.subTest(pending=pending),patch.object(worker,'backlog_full',AsyncMock(return_value=False)),\
    patch.object(worker,'source_has_unacknowledged',AsyncMock(return_value=pending)),\
    patch.object(worker.bot_work_client,'claim',AsyncMock(return_value=lease)),\
    patch.object(worker.bot_work_client,'finish',finish),patch.object(worker,'schedule',AsyncMock()),\
    patch.object(worker.bot_origin_rescan,'ensure_schema',AsyncMock()),patch.object(worker.bot_origin_rescan,'prepare',AsyncMock()):
    lease=type('Lease',(),{'expires':10**12})()
    worker.bot_work_client.claim.return_value=lease
    result=await worker.run_once(Pool(),None,None,None,1000,42,scan=AsyncMock(return_value='complete'))
    self.assertEqual(result,'complete')
    self.assertEqual(finish.await_args.args[-1],expected)

if __name__=='__main__': unittest.main()
