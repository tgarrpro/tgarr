import gzip,io,json,unittest,uuid
from unittest.mock import AsyncMock,patch
import central_seed_fetch as seeds,central_download_budget as budget
class Pool:
 def acquire(self):return self
 async def __aenter__(self):return self
 async def __aexit__(self,*args):pass
class Reply:
 def __init__(self,raw):self.data=io.BytesIO(raw);self.headers={'content-encoding':'gzip'}
 def __enter__(self):return self
 def __exit__(self,*args):pass
 def read(self,n):return self.data.read(n)
class SeedFetchTests(unittest.IsolatedAsyncioTestCase):
 async def test_gzip_bounded_batch_is_charged(self):
  raw=gzip.compress(json.dumps({'seeds':[{'username':'one'}]}).encode());requests=[]
  def get(req,timeout):requests.append(req);return Reply(raw)
  with patch.object(budget,'reserve',AsyncMock(return_value=uuid.uuid4())),patch.object(budget,'settle',AsyncMock()) as settle,patch('urllib.request.urlopen',side_effect=get):
   result=await seeds.fetch(Pool(),'https://example.invalid','test',3,262144)
  self.assertEqual(result,[{'username':'one'}]);self.assertEqual(settle.await_args.args[2],len(raw))
  self.assertIn('batch=3',requests[0].full_url);self.assertEqual(requests[0].get_header('Accept-encoding'),'gzip')
 async def test_no_budget_never_calls_network(self):
  with patch.object(budget,'reserve',AsyncMock(return_value=None)),patch('urllib.request.urlopen') as net:
   self.assertIsNone(await seeds.fetch(Pool(),'https://example.invalid','test',3,262144))
  net.assert_not_called()
 async def test_excessive_or_nonobject_seeds_rejected(self):
  for body in ({'seeds':[{}, {}, {}, {}]},{'seeds':['bad']}):
   raw=gzip.compress(json.dumps(body).encode())
   with patch.object(budget,'reserve',AsyncMock(return_value=uuid.uuid4())),patch.object(budget,'settle',AsyncMock()),patch('urllib.request.urlopen',return_value=Reply(raw)):
    with self.assertRaises(ValueError):await seeds.fetch(Pool(),'https://example.invalid','test',3,262144)
if __name__=='__main__':unittest.main()
