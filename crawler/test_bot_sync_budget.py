import unittest,uuid
from unittest.mock import AsyncMock,patch
import bot_sync,central_download_budget as budget
class Pool:
 def __init__(self):self.writes=[]
 def acquire(self):return self
 async def __aenter__(self):return self
 async def __aexit__(self,*args):pass
 async def fetchval(self,*args):return '0'
 async def execute(self,sql,*args):self.writes.append(sql)
class BotBudgetTests(unittest.IsolatedAsyncioTestCase):
 async def test_exhaustion_preserves_completed_page_and_never_starts_next_request(self):
  pool=Pool();calls=[]
  def fetch(base,cursor,with_wire):calls.append(cursor);return ({'items':[{}]*bot_sync.MAX_PAGE},123)
  with patch.object(budget,'reserve',AsyncMock(side_effect=[uuid.uuid4(),None])),patch.object(budget,'settle',AsyncMock()) as settle,patch.object(bot_sync,'apply_page',AsyncMock(return_value=20)) as apply:
   with self.assertRaisesRegex(RuntimeError,'budget exhausted'):
    await bot_sync.sync_once(pool,'https://example.invalid',fetch,budget_limit=262144)
  self.assertEqual(calls,[0]);self.assertEqual(apply.await_count,1);self.assertEqual(settle.await_args.args[2],123)
  self.assertFalse(any('bot_directory_checked_at' in sql for sql in pool.writes))
 async def test_failed_response_retains_conservative_reservation(self):
  pool=Pool()
  def fetch(*args):raise OSError('offline')
  with patch.object(budget,'reserve',AsyncMock(return_value=uuid.uuid4())),patch.object(budget,'settle',AsyncMock()) as settle:
   with self.assertRaises(OSError):await bot_sync.sync_once(pool,'https://example.invalid',fetch,budget_limit=262144)
  settle.assert_not_awaited()
class CadenceTests(unittest.TestCase):
 def test_retry_jitter_survives_restart(self):
  self.assertEqual(bot_sync.retry_delay(100+6*3600+1800,100),6*3600+1800)
  self.assertEqual(bot_sync.retry_delay(99,100),0)
  self.assertEqual(bot_sync.retry_delay(100+8*3600,100),0)
if __name__=='__main__':unittest.main()
