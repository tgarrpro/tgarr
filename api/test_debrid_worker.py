import unittest
from unittest.mock import AsyncMock,patch
import debrid_worker as worker
from debrid_real import ProviderError

class Conn:
 async def __aenter__(self): return self
 async def __aexit__(self,*args): pass
class Pool:
 def acquire(self): return Conn()

class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_provider_acceptance_is_recorded_once(self):
  row={'info_hash':'a'*40,'magnet':'magnet:?xt=urn:btih:'+'a'*40,'torrent':None}
  provider=type('Provider',(),{})(); provider.add_magnet=AsyncMock(return_value='ABC123')
  with patch.object(worker.debrid_jobs,'claim',AsyncMock(return_value=row)), \
       patch.object(worker.debrid_jobs,'provider_added',AsyncMock(return_value=True)) as saved:
   self.assertEqual(await worker.submit_once(Pool(),provider),'waiting')
  provider.add_magnet.assert_awaited_once(); saved.assert_awaited_once()

 async def test_rejected_limit_retries_but_timeout_is_ambiguous(self):
  row={'info_hash':'a'*40,'magnet':'magnet:?xt=urn:btih:'+'a'*40,'torrent':None}
  provider=type('Provider',(),{})(); provider.add_magnet=AsyncMock(side_effect=ProviderError(429,retry_after='120'))
  with patch.object(worker.debrid_jobs,'claim',AsyncMock(return_value=row)), \
       patch.object(worker.debrid_jobs,'add_outcome',AsyncMock(return_value=True)) as outcome:
   self.assertEqual(await worker.submit_once(Pool(),provider),'pending')
   self.assertEqual(outcome.await_args.args[2:],('pending',120))
   provider.add_magnet.side_effect=ProviderError(None)
   self.assertEqual(await worker.submit_once(Pool(),provider),'ambiguous')
   self.assertEqual(outcome.await_args.args[2:],('ambiguous',None))

 async def test_reconciliation_adopts_only_unique_verified_hash(self):
  h='a'*40; provider=type('Provider',(),{})()
  provider.torrents=AsyncMock(return_value=[{'id':'ABC123','hash':h}])
  provider.info=AsyncMock(return_value={'id':'ABC123','hash':h,'status':'magnet_conversion','files':[],'links':[]})
  with patch.object(worker.debrid_jobs,'claim_ambiguous',AsyncMock(return_value={'info_hash':h})), \
       patch.object(worker.debrid_jobs,'reconcile_result',AsyncMock(return_value='waiting')) as saved:
   self.assertEqual(await worker.reconcile_once(Pool(),provider),'waiting')
   self.assertEqual(saved.await_args.args[1:],(h,'ABC123'))
   provider.torrents.return_value=[{'id':'ABC123','hash':h},{'id':'DEF456','hash':h}]
   saved.return_value='ambiguous'
   self.assertEqual(await worker.reconcile_once(Pool(),provider),'ambiguous')
   self.assertEqual(saved.await_args.args[1:],(h,))
   provider.torrents.return_value=[{'id':str(i),'hash':h if i==0 else 'b'*40} for i in range(100)]
   self.assertEqual(await worker.reconcile_once(Pool(),provider),'ambiguous')
   self.assertEqual(saved.await_args.args[1:],(h,))
   self.assertEqual(saved.await_args.kwargs,{'absent':False,'queued':False})      # a full page proves nothing
   provider.torrents.return_value=[{'id':'OTHER','hash':'b'*40}]
   self.assertEqual(await worker.reconcile_once(Pool(),provider),'ambiguous')
   self.assertEqual(saved.await_args.kwargs,{'absent':True,'queued':False})       # the whole list, and it is not there
   provider.torrents=AsyncMock(side_effect=RuntimeError('no list'))
   self.assertEqual(await worker.reconcile_once(Pool(),provider),'ambiguous')
   self.assertEqual(saved.await_args.kwargs,{'absent':False,'queued':False})      # a list that cannot be read proves nothing
   # a provider with a queue of its own: a job in it has arrived and is never taken for missing
   provider.torrents=AsyncMock(return_value=[{'id':'OTHER','hash':'b'*40}])
   provider.queued=AsyncMock(return_value=[h])
   self.assertEqual(await worker.reconcile_once(Pool(),provider),'ambiguous')
   self.assertEqual(saved.await_args.kwargs,{'absent':False,'queued':True})
   provider.queued=AsyncMock(return_value=['c'*40])
   self.assertEqual(await worker.reconcile_once(Pool(),provider),'ambiguous')
   self.assertEqual(saved.await_args.kwargs,{'absent':True,'queued':False})
   provider.queued=AsyncMock(side_effect=RuntimeError('no queue list'))     # then nothing is known
   self.assertEqual(await worker.reconcile_once(Pool(),provider),'ambiguous')
   self.assertEqual(saved.await_args.kwargs,{'absent':False,'queued':False})

 async def test_reclaim_takes_a_stalled_job_off_the_provider_and_fails_it(self):
  h='a'*40; provider=type('Provider',(),{})()
  self.assertEqual(await worker.reclaim_once(Pool(),provider),'idle')      # a provider that cannot remove: nothing is claimed
  provider.remove=AsyncMock()
  job={'info_hash':h,'provider_id':'ID','provider_progress':47.8,'hours':3}
  with patch.object(worker.debrid_jobs,'claim_abandoned',AsyncMock(return_value=None)), \
       patch.object(worker.debrid_jobs,'claim_stalled',AsyncMock(return_value=job)), \
       patch.object(worker.debrid_jobs,'poll_outcome',AsyncMock(return_value='failed')) as outcome:
   self.assertEqual(await worker.reclaim_once(Pool(),provider),'failed')
   provider.remove.assert_awaited_once_with('ID')
   self.assertEqual(outcome.await_args.args[1:],(h,'ID','failed'))
   provider.remove=AsyncMock(side_effect=RuntimeError('provider away'))    # not removed: not failed, looked at again later
   self.assertEqual(await worker.reclaim_once(Pool(),provider),'waiting')
   self.assertEqual(outcome.await_args.args[1:],(h,'ID','waiting',3600))
  provider.remove=AsyncMock()
  with patch.object(worker.debrid_jobs,'claim_abandoned',AsyncMock(return_value={'info_hash':h,'provider_id':'ID'})), \
       patch.object(worker.debrid_jobs,'released',AsyncMock()) as released:
   self.assertEqual(await worker.reclaim_once(Pool(),provider),'released')
   released.assert_awaited_once()

 async def test_an_add_the_provider_queued_is_kept_as_queued(self):
  h='a'*40; provider=type('Provider',(),{})()
  provider.add_magnet=AsyncMock(side_effect=worker.ProviderError(None,'QUEUED'))
  with patch.object(worker.debrid_jobs,'claim',AsyncMock(return_value={'info_hash':h,'magnet':'magnet:?xt=urn:btih:'+h,'torrent':None})),        patch.object(worker.debrid_jobs,'add_outcome',AsyncMock(return_value=True)) as outcome:
   self.assertEqual(await worker.submit_once(Pool(),provider),'ambiguous')
   self.assertEqual(outcome.await_args.kwargs,{'queued':True})
   provider.add_magnet=AsyncMock(side_effect=worker.ProviderError(None))
   self.assertEqual(await worker.submit_once(Pool(),provider),'ambiguous')
   self.assertEqual(outcome.await_args.kwargs,{'queued':False})

 async def test_poll_selects_then_confirms_provider_before_local_completion(self):
  h='a'*40; provider=type('Provider',(),{})()
  provider.info=AsyncMock(return_value={'id':'ABC','hash':h,'status':'waiting_files_selection',
   'files':[{'id':4,'path':'/Show/S01E01.mkv','bytes':100,'selected':0}],'links':[]})
  provider.select_files=AsyncMock()
  with patch.object(worker.debrid_jobs,'claim_poll',AsyncMock(return_value={'info_hash':h,'provider_id':'ABC'})), \
       patch.object(worker.debrid_jobs,'begin_select',AsyncMock(return_value=True)) as begin, \
       patch.object(worker.debrid_jobs,'poll_outcome',AsyncMock(return_value='waiting')) as finish:
   self.assertEqual(await worker.poll_once(Pool(),provider),'waiting')
   begin.assert_awaited_once(); provider.select_files.assert_awaited_once_with('ABC',[4])
   self.assertEqual(finish.await_args.args[3:],('waiting',60,100,None))
   provider.info.return_value={'id':'ABC','hash':h,'status':'downloaded',
    'files':[{'id':4,'path':'/Show/S01E01.mkv','bytes':100,'selected':1}],
    'links':['https://files.example.org/secret']}
   finish.return_value='ready'
   self.assertEqual(await worker.poll_once(Pool(),provider),'ready')
   self.assertEqual(finish.await_args.args[3:],('ready',None,100,None))
   self.assertEqual(provider.select_files.await_count,1)

 async def test_what_the_provider_calls_failed_is_given_up_and_taken_off_the_provider(self):
  h='c'*40; provider=type('Provider',(),{})()
  provider.info=AsyncMock(return_value={'id':'ABC','hash':h,'status':'error','files':[],'links':[],'progress':100.0})
  provider.remove=AsyncMock()
  with patch.object(worker.debrid_jobs,'claim_poll',AsyncMock(return_value={'info_hash':h,'provider_id':'ABC'})), \
       patch.object(worker.debrid_jobs,'note_progress',AsyncMock()) as noted, \
       patch.object(worker.debrid_jobs,'poll_outcome',AsyncMock(return_value='failed')) as finish:
   self.assertEqual(await worker.poll_once(Pool(),provider),'failed')
   provider.remove.assert_awaited_once_with('ABC'); noted.assert_not_awaited()
   self.assertEqual(finish.await_args.args[3:],('failed',None,None,None))
   provider.remove=AsyncMock(side_effect=RuntimeError('provider away'))    # the job is given up all the same
   self.assertEqual(await worker.poll_once(Pool(),provider),'failed')
   del provider.remove                                                     # a provider that cannot remove
   self.assertEqual(await worker.poll_once(Pool(),provider),'failed')

 async def test_selection_timeout_rechecks_info_before_retry(self):
  h='b'*40; provider=type('Provider',(),{})()
  provider.info=AsyncMock(return_value={'id':'ABC','hash':h,'status':'waiting_files_selection',
   'files':[{'id':1,'path':'/film.mkv','bytes':10,'selected':0}],'links':[]})
  provider.select_files=AsyncMock(side_effect=TimeoutError())
  with patch.object(worker.debrid_jobs,'claim_poll',AsyncMock(return_value={'info_hash':h,'provider_id':'ABC'})), \
       patch.object(worker.debrid_jobs,'begin_select',AsyncMock(return_value=True)), \
       patch.object(worker.debrid_jobs,'poll_outcome',AsyncMock(return_value='waiting')) as finish:
   self.assertEqual(await worker.poll_once(Pool(),provider),'waiting')
   self.assertEqual(finish.await_args.args[3:],('waiting',300,None,None))
   provider.info.return_value={'id':'ABC','hash':h,'status':'queued',
    'files':[{'id':1,'path':'/film.mkv','bytes':10,'selected':1}],'links':[]}
   self.assertEqual(await worker.poll_once(Pool(),provider),'waiting')
   self.assertEqual(provider.select_files.await_count,1)

if __name__=='__main__': unittest.main()
