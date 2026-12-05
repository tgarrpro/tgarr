import ast,asyncio,logging,os,gzip,json,unittest
from pathlib import Path
from unittest.mock import AsyncMock,patch
import upload_budget
source=Path(os.environ.get('TGARR_TEST_CRAWLER_MAIN',Path(__file__).with_name('main.py'))).read_text(encoding='utf8');tree=ast.parse(source)
fn=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='_central_resolve');fn.returns=None
class Pool:
 def acquire(self):return self
 async def __aenter__(self):return self
 async def __aexit__(self,*args):pass
class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_budget_exhaustion_keeps_local_rows_and_never_posts(self):
  post=AsyncMock(return_value={'resolved':{'id':{'msg_id':1}}})
  ns={'db_pool':Pool(),'_instance_uuid_val':AsyncMock(return_value='instance'),'_central_post':post,'gzip':gzip,'json':json,'os':os,'log':logging.getLogger('test')}
  exec(compile(ast.fix_missing_locations(ast.Module(body=[fn],type_ignores=[])),'main.py','exec'),ns)
  with patch.object(upload_budget,'reserve',AsyncMock(return_value=False)):
   self.assertEqual(await ns['_central_resolve'](['id']),{})
  post.assert_not_awaited()
  with patch.object(upload_budget,'reserve',AsyncMock(return_value=True)) as reserve:
   self.assertEqual(await ns['_central_resolve'](['id']),{'id':{'msg_id':1}})
  self.assertGreater(reserve.await_args.args[1],0);post.assert_awaited_once()
if __name__=='__main__':unittest.main()
