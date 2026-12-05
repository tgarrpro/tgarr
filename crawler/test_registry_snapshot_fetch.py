import gzip,io,json,unittest,urllib.error,uuid
from unittest.mock import AsyncMock,patch
import registry_snapshot_fetch as fetch
import central_download_budget as budget
class Pool:
 def acquire(self):return self
 async def __aenter__(self):return self
 async def __aexit__(self,*a):pass
class Reply:
 def __init__(self,data):self.data=io.BytesIO(data);self.headers={'content-encoding':'gzip'}
 def __enter__(self):return self
 def __exit__(self,*a):pass
 def read(self,n):return self.data.read(n)
class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_success_settles_wire_and_sends_validator(self):
  raw=gzip.compress(json.dumps({'complete':True}).encode());requests=[]
  def reply(req,timeout):requests.append(req);return Reply(raw)
  with patch.object(budget,'reserve',AsyncMock(return_value=uuid.uuid4())),patch.object(budget,'settle',AsyncMock()) as settle,patch('urllib.request.urlopen',side_effect=reply):
   status,body=await fetch.fetch(Pool(),'https://example.invalid','test','sfw','a','0'*64,262144)
  self.assertEqual(status,'ok');self.assertTrue(body['complete']);self.assertEqual(settle.await_args.args[2],len(raw));self.assertEqual(requests[0].get_header('If-none-match'),'"'+'0'*64+'"')
 async def test_no_budget_never_connects(self):
  with patch.object(budget,'reserve',AsyncMock(return_value=None)),patch('urllib.request.urlopen') as net:
   status,_=await fetch.fetch(Pool(),'https://example.invalid','test','sfw','',None,0)
  self.assertEqual(status,'budget');net.assert_not_called()
 async def test_304_requires_matching_validator(self):
  digest='a'*64
  def err(req,timeout):raise urllib.error.HTTPError(req.full_url,304,'',{'ETag':'"'+digest+'"'},None)
  with patch.object(budget,'reserve',AsyncMock(return_value=uuid.uuid4())),patch.object(budget,'settle',AsyncMock()) as settle,patch('urllib.request.urlopen',side_effect=err):
   status,_=await fetch.fetch(Pool(),'https://example.invalid','test','sfw','',digest,262144)
  self.assertEqual(status,'unchanged');self.assertEqual(settle.await_args.args[2],0)
 async def test_retry_after_is_bounded_and_accounted(self):
  def err(req,timeout):raise urllib.error.HTTPError(req.full_url,429,'',{'Retry-After':'999999'},None)
  with patch.object(budget,'reserve',AsyncMock(return_value=uuid.uuid4())),patch.object(budget,'settle',AsyncMock()) as settle,patch('urllib.request.urlopen',side_effect=err):
   status,seconds=await fetch.fetch(Pool(),'https://example.invalid','test','sfw','',None,262144)
  self.assertEqual((status,seconds),('backoff',43200));self.assertEqual(settle.await_args.args[2],0)
  self.assertEqual(fetch.retry_seconds('garbage'),3600);self.assertEqual(fetch.retry_seconds('-1'),1)
 async def test_bounded_error_body_is_accounted_for(self):
  for code,expected in [(404,'unsupported'),(403,'error')]:
   def err(req,timeout):raise urllib.error.HTTPError(req.full_url,code,'',{},None)
   with patch.object(budget,'reserve',AsyncMock(return_value=uuid.uuid4())),patch.object(budget,'settle',AsyncMock()) as settle,patch('urllib.request.urlopen',side_effect=err):
    status,_=await fetch.fetch(Pool(),'https://example.invalid','test','sfw','',None,262144)
   self.assertEqual(status,expected);self.assertEqual(settle.await_args.args[2],0)
class ProbeTests(unittest.IsolatedAsyncioTestCase):
 async def test_supported_and_old_center_with_markers(self):
  for body,expected in [({'channels':[], 'snapshot_v1':True},'supported'),
                        ({'channels':[{}, {}, {}, {}]},'unsupported')]:
   raw=gzip.compress(json.dumps(body).encode());requests=[]
   def get(req,timeout):requests.append(req);return Reply(raw)
   with patch.object(budget,'reserve',AsyncMock(return_value=uuid.uuid4())),patch.object(budget,'settle',AsyncMock()) as settle,patch('urllib.request.urlopen',side_effect=get):
    self.assertEqual(await fetch.probe(Pool(),'https://example.invalid','test',262144),expected)
   self.assertIn('limit=1',requests[0].full_url);self.assertEqual(settle.await_args.args[2],len(raw))
 async def test_excessive_response_does_not_claim_support_or_refund(self):
  raw=gzip.compress(json.dumps({'channels':[{}]*5,'snapshot_v1':True}).encode())
  with patch.object(budget,'reserve',AsyncMock(return_value=uuid.uuid4())),patch.object(budget,'settle',AsyncMock()) as settle,patch('urllib.request.urlopen',return_value=Reply(raw)):
   self.assertEqual(await fetch.probe(Pool(),'https://example.invalid','test',262144),'error')
  settle.assert_not_awaited()
if __name__=='__main__':unittest.main()
