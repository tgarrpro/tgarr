import unittest
import bot_bootstrap_report,upload_budget
class DB:
 def acquire(self): return self
 async def __aenter__(self): return self
 async def __aexit__(self,*args): pass
 async def fetchval(self,sql,*args):
  if 'instance_uuid' in sql: return 'test'
  if 'reserved_bytes' in sql: return 0
  raise AssertionError(sql)
 async def fetchrow(self,*args): return {'reserved_bytes':0,'bot_reserved_bytes':0}
 async def execute(self,*args): pass
 async def fetch(self,sql,*args):
  if 'SELECT DISTINCT h.alias' in sql: return []
  if 'SELECT h.*' in sql: return [{'chat_id':-1,'chat_username':'pubgroup','sender_id':2,'sender_username':'sender','message_id':3,'alias':'somebot','start_payload':'payload','title':'Title'}]
  raise AssertionError(sql)
class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_no_budget_keeps_bootstrap_evidence_pending(self):
  async def post(*args): raise AssertionError('unexpected network call')
  with self.assertRaises(upload_budget.Exhausted): await bot_bootstrap_report.report_once(DB(),post,1)
if __name__=='__main__': unittest.main()
