import asyncio,asyncpg,os,tempfile
import debrid_jobs as jobs
import debrid_worker
from debrid_real import ProviderError
async def main():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  await c.execute('''CREATE TEMP TABLE debrid_jobs(info_hash text primary key,magnet text,torrent bytea,category text,name text,
   state text default 'pending',provider_id text,retry_after timestamptz,created_at timestamptz default now(),updated_at timestamptz default now())''')
  await c.execute('CREATE TEMP TABLE debrid_categories(name text primary key,created_at timestamptz default now())')
  await c.execute('''CREATE TEMP TABLE debrid_job_attempts(info_hash text,provider text,account_fingerprint text,
   rejected_at timestamptz default now(),primary key(info_hash,provider,account_fingerprint))''')
  await jobs.ensure_schema(c)
  h='0123456789abcdef0123456789abcdef01234567'
  magnet='magnet:?xt=urn:btih:'+h+'&dn=private-name'
  assert await jobs.enqueue(c,magnet=magnet,category='tv')==h
  assert await jobs.enqueue(c,magnet=magnet,category='tv')==h
  assert await c.fetchval('SELECT count(*) FROM debrid_jobs')==1
  assert (await jobs.claim(c))['info_hash']==h
  await jobs.recover(c)
  assert await c.fetchval('SELECT state FROM debrid_jobs WHERE info_hash=$1',h)=='ambiguous'
  assert await jobs.claim(c) is None
  assert not await jobs.provider_added(c,h,'ABC123')
  await c.execute("UPDATE debrid_jobs SET state='pending' WHERE info_hash=$1",h)
  assert (await jobs.claim(c))['info_hash']==h
  assert await jobs.provider_added(c,h,'ABC123')
  assert await c.fetchval('SELECT state FROM debrid_jobs WHERE info_hash=$1',h)=='waiting'
  assert (await jobs.claim_poll(c))['info_hash']==h
  assert await jobs.begin_select(c,h,'ABC123')
  await jobs.recover(c)
  assert await jobs.claim_poll(c) is None
  await c.execute("UPDATE debrid_jobs SET retry_after=now()-interval '1 second' WHERE info_hash=$1",h)
  assert (await jobs.claim_poll(c))['info_hash']==h
  assert await jobs.poll_outcome(c,h,'ABC123','ready',total_bytes=100)=='ready'
  assert await c.fetchval('SELECT total_bytes FROM debrid_jobs WHERE info_hash=$1',h)==100
  class Context:
   async def __aenter__(self): return c
   async def __aexit__(self,*args): pass
  class Pool:
   def acquire(self): return Context()
  class DownloadProvider:
   async def info(self,provider_id,expected_hash=None):
    return {'id':provider_id,'hash':h,'status':'downloaded',
     'files':[{'id':1,'path':'/Example/episode.mkv','bytes':100,'selected':1}],
     'links':['https://files.example/link']}
   async def unrestrict(self,link): return {'filesize':100,'download':'https://files.example/download'}
  def transfer(url,output,expected_size):
   assert expected_size==100
   return output.write(b'x'*100)
  with tempfile.TemporaryDirectory() as root:
   assert await debrid_worker.download_once(Pool(),DownloadProvider(),root,transfer)=='completed'
   row=await c.fetchrow('SELECT state,completed_bytes,content_path FROM debrid_jobs WHERE info_hash=$1',h)
   assert row['state']=='completed' and row['completed_bytes']==100
   with open(os.path.join(root,row['content_path']),'rb') as f: assert f.read()==b'x'*100
  h2='f'*40
  await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h2)
  class Provider:
   async def add_magnet(self,magnet): raise ProviderError(429,retry_after='120')
  assert await debrid_worker.submit_once(Pool(),Provider())=='pending'
  row=await c.fetchrow('SELECT state,retry_after>now() delayed FROM debrid_jobs WHERE info_hash=$1',h2)
  assert row['state']=='pending' and row['delayed']
  assert await jobs.claim(c) is None
  h3='e'*40
  await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h3)
  assert (await jobs.claim(c))['info_hash']==h3
  await jobs.recover(c)
  assert (await jobs.claim_ambiguous(c))['info_hash']==h3
  assert await jobs.reconcile_result(c,h3)=='ambiguous'
  assert await jobs.claim_ambiguous(c) is None
  await c.execute("UPDATE debrid_jobs SET retry_after=now()-interval '1 second' WHERE info_hash=$1",h3)
  assert (await jobs.claim_ambiguous(c))['info_hash']==h3
  assert await jobs.reconcile_result(c,h3,'RECOVERED')=='waiting'
  await c.execute("UPDATE debrid_jobs SET state='deleted',deleted_previous_state='waiting' WHERE info_hash=$1",h3)
  assert await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h3)==h3
  assert await c.fetchval('SELECT state FROM debrid_jobs WHERE info_hash=$1',h3)=='waiting'
  h4='d'*40
  await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h4)
  await c.execute("UPDATE debrid_jobs SET state='deleted',deleted_previous_state='ambiguous' WHERE info_hash=$1",h4)
  await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h4)
  assert await c.fetchval('SELECT state FROM debrid_jobs WHERE info_hash=$1',h4)=='ambiguous'
  h5='c'*40
  await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h5)
  await c.execute("UPDATE debrid_jobs SET state='downloading',provider_id='ACTIVE',updated_at=now() WHERE info_hash=$1",h5)
  await jobs.recover_stale_downloads(c)
  assert await c.fetchval('SELECT state FROM debrid_jobs WHERE info_hash=$1',h5)=='downloading'
  await c.execute("UPDATE debrid_jobs SET updated_at=now()-interval '3 minutes' WHERE info_hash=$1",h5)
  await jobs.recover_stale_downloads(c)
  assert await c.fetchval('SELECT state FROM debrid_jobs WHERE info_hash=$1',h5)=='ready'
  h6='b'*40; first=('real-debrid','a'*64); other=('real-debrid','b'*64)
  await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h6,binding=first)
  assert await jobs.claim(c,other) is None
  assert (await jobs.claim(c,first))['info_hash']==h6
  try:
   await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h6,binding=other)
   raise AssertionError('different provider account must not take over a job')
  except ValueError: pass
  assert await jobs.reject_and_reassign(c,h6,first,[first,other])=='pending'
  assert (await jobs.claim(c,other))['info_hash']==h6
  assert await jobs.reject_and_reassign(c,h6,other,[first,other])=='failed'
  assert await jobs.claim(c,first) is None and await jobs.claim(c,other) is None
  print('PASS: local deduplication and ambiguous provider-add recovery')
 finally: await c.close()
asyncio.run(main())
