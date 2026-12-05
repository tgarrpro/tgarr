import ast,asyncio,os,unittest
from pathlib import Path
from unittest.mock import AsyncMock
class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_worker_preserves_automatic_queue_without_resending(self):
  path=Path(os.environ.get('TGARR_TEST_BOT_MEDIA_JOBS','bot_media_jobs.py'))
  tree=ast.parse(path.read_text(encoding='utf8'))
  node=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='worker')
  class Conn:
   def __init__(self):self.sql=[]
   async def __aenter__(self):return self
   async def __aexit__(self,*args):pass
   async def execute(self,sql,*args):self.sql.append(sql)
  conn=Conn()
  class Pool:
   def acquire(self):return conn
  ns={'asyncio':asyncio,'run_once':AsyncMock(side_effect=asyncio.CancelledError)}
  exec(compile(ast.Module(body=[node],type_ignores=[]),'bot_media_jobs.py','exec'),ns)
  with self.assertRaises(asyncio.CancelledError):await ns['worker'](Pool(),None,None,1,None)
  self.assertIn("auto_index AND state IN ('pending','running')",conn.sql[0])
  self.assertIn("state='skipped'",conn.sql[0])
 def test_per_item_scheduler_is_not_started(self):
  path=Path(os.environ.get('TGARR_TEST_CRAWLER_MAIN','crawler_main.py'))
  tree=ast.parse(path.read_text(encoding='utf8'))
  scheduled=[n for n in ast.walk(tree) if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)
   and n.func.attr=='create_task' and n.args and isinstance(n.args[0],ast.Call)
   and isinstance(n.args[0].func,ast.Name) and n.args[0].func.id=='bot_media_index_worker']
  self.assertEqual(scheduled,[])
if __name__=='__main__':unittest.main()
