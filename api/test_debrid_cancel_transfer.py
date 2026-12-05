import asyncio,threading,time,unittest
from unittest.mock import AsyncMock,patch
import debrid_worker as worker
class Conn:
 async def __aenter__(self): return self
 async def __aexit__(self,*args): pass
class Pool:
 def acquire(self): return Conn()
class Provider:
 async def info(self,*args): return {}
 async def unrestrict(self,*args): return {'filesize':3,'download':'https://files.example/a'}
class Tests(unittest.IsolatedAsyncioTestCase):
 def test_runner_shutdown_propagates_without_affecting_other_events(self):
  outer=threading.Event(); first=worker._TransferStop(outer); second=worker._TransferStop(outer)
  first.set(); self.assertTrue(first.is_set()); self.assertFalse(second.is_set()); self.assertFalse(outer.is_set())
  outer.set(); self.assertTrue(second.is_set())

 async def test_unchecked_account_stops_default_transfer(self):
  event_seen=[]; runner_stop=threading.Event()
  def transfer(url,output,expected_size,stop=None,**kwargs):
   assert stop is not None
   deadline=time.monotonic()+2
   while not stop.is_set() and time.monotonic()<deadline: time.sleep(.01)
   event_seen.append(stop.is_set())
   raise RuntimeError('cancelled')
  def storage(root,info_hash,path,size,fetch,stop,resume_key):
   return fetch(object())
  original_sleep=asyncio.sleep
  async def quick_sleep(seconds): await original_sleep(0.01)
  manifest={'status':'downloaded','files':[{'path':'a.mkv','size':3,'selected':True}],'links':['link']}
  with patch.object(worker.debrid_jobs,'claim_download',AsyncMock(return_value={'info_hash':'a'*40,'provider_id':'id','total_bytes':3})),\
   patch.object(worker.debrid_jobs,'download_outcome',AsyncMock(return_value='waiting')),\
   patch.object(worker.debrid_config,'load_all',AsyncMock(return_value={})),\
   patch.object(worker.debrid_config,'active',return_value=[]),\
   patch.object(worker.debrid_manifest,'parse_info',return_value=manifest),\
   patch.object(worker.debrid_storage,'store',side_effect=storage),\
   patch.object(worker.asyncio,'sleep',side_effect=quick_sleep):
   result=await worker.download_once(Pool(),Provider(),'/tmp',transfer=transfer,stop=runner_stop,binding=('provider','account'))
  self.assertEqual(result,'waiting'); self.assertEqual(event_seen,[True]); self.assertFalse(runner_stop.is_set())
if __name__=='__main__': unittest.main()
