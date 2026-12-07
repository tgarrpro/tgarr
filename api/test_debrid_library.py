import unittest
from unittest.mock import AsyncMock,patch
import debrid_library as lib
import debrid_worker as worker

G=1024**3


class Ctx:
 async def __aenter__(self): return object()
 async def __aexit__(self,*a): pass
class Pool:
 def acquire(self): return Ctx()


class Tests(unittest.IsolatedAsyncioTestCase):
 def test_a_pack_is_listed_by_path_with_numbers_in_order(self):
  paths=['P/Videos/b.flv','P/Issue 10.pdf','P/issue 9.pdf','P/UK/Edition - 39.pdf','P/UK/Edition - 38.pdf','P/a.jpg']
  self.assertEqual(sorted(paths,key=lib._path_order),
                   ['P/a.jpg','P/issue 9.pdf','P/Issue 10.pdf','P/UK/Edition - 38.pdf','P/UK/Edition - 39.pdf','P/Videos/b.flv'])

 def test_only_tgarr_categories_are_shelved(self):
  self.assertEqual(lib.root_of('books'),'debrid')
  self.assertEqual(lib.root_of('books-18'),'debrid18')
  for other in ('tv','tv-debrid','radarr','Books','',None,5): self.assertIsNone(lib.root_of(other))

 def test_plan(self):
  one=[{'path':'A Book.epub','size':5*G}]
  self.assertEqual(lib.plan(one),(['A Book.epub'],False))              # one file is fetched, whatever its size
  small=[{'path':'b/1.pdf','size':10},{'path':'b/2.pdf','size':20},{'path':'b/info.nfo','size':1},{'path':'b/setup.exe','size':9}]
  self.assertEqual(lib.plan(small),(['b/1.pdf','b/2.pdf'],False))      # a small pack: what a shelf can show, no question
  big=[{'path':'m/%04d.pdf'%i,'size':G//10} for i in range(40)]+[{'path':'m/read me.url','size':1}]
  paths,ask=lib.plan(big)
  self.assertTrue(ask); self.assertEqual(len(paths),40)                # a large pack waits for a choice
  odd=[{'path':'x/a.bin','size':1},{'path':'x/b.dat','size':2}]
  self.assertEqual(lib.plan(odd),(['x/a.bin','x/b.dat'],False))        # nothing known: all of it rather than nothing

 def test_chosen_of(self):
  self.assertIsNone(lib.chosen_of({'chosen':None})); self.assertIsNone(lib.chosen_of({}))
  self.assertEqual(lib.chosen_of({'chosen':'["a.pdf","b.pdf"]'}),{'a.pdf','b.pdf'})

 async def test_poll_plans_a_shelf_job_and_leaves_arr_jobs_alone(self):
  h='a'*40; provider=type('P',(),{})()
  files=[{'id':1,'path':'/m/1.pdf','bytes':700,'selected':1},{'id':2,'path':'/m/x.nfo','bytes':5,'selected':1}]
  provider.info=AsyncMock(return_value={'id':'ID','hash':h,'status':'downloaded','files':files,'links':['https://f.example/1','https://f.example/2'],'filename':'M'})
  for category,recorded,total in (('books',True,700),('tv-debrid',False,705)):
   with patch.object(worker.debrid_jobs,'claim_poll',AsyncMock(return_value={'info_hash':h,'provider_id':'ID','category':category})), \
        patch.object(worker.debrid_jobs,'poll_outcome',AsyncMock(return_value='ready')) as outcome, \
        patch.object(worker.debrid_library,'record',AsyncMock(return_value=700)) as record:
    self.assertEqual(await worker.poll_once(Pool(),provider),'ready')
    self.assertEqual(record.await_count,int(recorded))
    self.assertEqual(outcome.await_args.args[5],total)


if __name__=='__main__': unittest.main()
