import ast,asyncio,gzip,io,json,logging,os,time,unittest,urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import registry_cadence
source=Path(os.environ.get('TGARR_TEST_CRAWLER_MAIN',Path(__file__).with_name('main.py'))).read_text(encoding='utf8')
tree=ast.parse(source);fn=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='registry_puller');fn.returns=None
class Stop(BaseException):pass
class DB:
 def __init__(self):self.writes=[]
 def acquire(self):return self
 async def __aenter__(self):return self
 async def __aexit__(self,*args):pass
 async def fetchval(self,sql,*args):
  if "instance_uuid" in sql:return 'instance'
  if 'EXISTS(SELECT 1 FROM discovered)' in sql:return True
  if "nsfw_enabled" in sql:return 'true'
  if 'INSERT INTO discovered' in sql:return True
  return None
 async def fetch(self,*args):return []
 async def execute(self,sql,*args):self.writes.append(sql);return 'OK'
class Response:
 def __init__(self,body):self.buf=io.BytesIO(gzip.compress(json.dumps(body).encode()));self.headers={'content-encoding':'gzip'}
 def __enter__(self):return self
 def __exit__(self,*args):pass
 def read(self,n):return self.buf.read(n)
class Tests(unittest.IsolatedAsyncioTestCase):
 async def run_case(self,fail_adult):
  db=DB();calls=[]
  async def sleep(_):raise Stop()
  fake=SimpleNamespace(sleep=sleep,to_thread=asyncio.to_thread)
  ns={'db_pool':db,'asyncio':fake,'time':time,'log':logging.getLogger('test'),'REGISTRY_PULL_INTERVAL_SEC':43200,
      'REGISTRY_FULL_PULL_SEC':604800,'REGISTRY_PULL_ENABLED':True,'REGISTRY_URL':'https://example.invalid','TGARR_UA':'test','urllib':__import__('urllib'),
      '_iso_or_none':lambda x:None}
  exec(compile(ast.fix_missing_locations(ast.Module(body=[fn],type_ignores=[])),'main.py','exec'),ns)
  def request(req,timeout):
   calls.append(req)
   if 'audience=nsfw' in req.full_url and fail_adult:raise OSError('unavailable')
   return Response({'channels':[{'username':'samplechan'}] if 'audience=sfw' in req.full_url else []})
  with patch.object(registry_cadence,'initial_delay',return_value=0),patch('urllib.request.urlopen',side_effect=request):
   with self.assertRaises(Stop):await ns['registry_puller']()
  return db,calls
 async def test_gzip_and_success_marker_only_after_every_audience(self):
  db,calls=await self.run_case(False)
  self.assertEqual(len(calls),2)
  self.assertTrue(all(r.get_header('Accept-encoding')=='gzip' for r in calls))
  self.assertTrue(any('registry_pull_checked_at' in x for x in db.writes))
  self.assertTrue(any('registry_full_pull_at' in x for x in db.writes))
 async def test_partial_failure_does_not_mark_pull_as_complete(self):
  db,calls=await self.run_case(True)
  self.assertEqual(len(calls),2)
  self.assertFalse(any('registry_pull_checked_at' in x or 'registry_full_pull_at' in x for x in db.writes))
if __name__=='__main__':unittest.main()
