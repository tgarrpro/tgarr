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
  def transfer(url,output,expected_size,stop=None,**resume):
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
  # an uncertain add is not left waiting for ever
  state=lambda x:c.fetchval('SELECT state FROM debrid_jobs WHERE info_hash=$1',x)
  async def look(x,**seen):
   await c.execute("UPDATE debrid_jobs SET retry_after=NULL WHERE info_hash=$1",x)
   assert (await jobs.claim_ambiguous(c))['info_hash']==x
   return await jobs.reconcile_result(c,x,**seen)
  await c.execute("UPDATE debrid_jobs SET state='completed' WHERE state NOT IN ('completed','failed','deleted')")
  h7='7'*40
  await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h7)
  assert (await jobs.claim(c))['info_hash']==h7
  await jobs.recover(c)                                  # stopped mid-add: uncertain
  assert await look(h7,absent=True)=='ambiguous'         # not in the list once: may only be late
  assert await c.fetchval('SELECT retry_after>now() FROM debrid_jobs WHERE info_hash=$1',h7)
  assert await look(h7,absent=True)=='pending'           # still not there a quarter of an hour on: send it again
  assert (await jobs.claim(c))['info_hash']==h7
  assert await jobs.provider_added(c,h7,'SECOND')
  assert await c.fetchval('SELECT attempts FROM debrid_jobs WHERE info_hash=$1',h7)==0
  h8='8'*40
  await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h8)
  assert (await jobs.claim(c))['info_hash']==h8
  await jobs.recover(c)
  for n in range(jobs.MAX_RECONCILES-1):                 # a provider whose list cannot be read
   assert await look(h8)=='ambiguous',n
  assert await look(h8)=='failed'
  assert await jobs.claim_ambiguous(c) is None
  # adding a failed job again is a fresh attempt, also after it was removed
  assert await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h8)==h8
  row=await c.fetchrow('SELECT state,provider_id,attempts FROM debrid_jobs WHERE info_hash=$1',h8)
  assert (row['state'],row['provider_id'],row['attempts'])==('pending',None,0)
  await c.execute("UPDATE debrid_jobs SET state='deleted',deleted_previous_state='failed',provider_id='GONE' WHERE info_hash=$1",h8)
  assert await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h8)==h8
  row=await c.fetchrow('SELECT state,provider_id FROM debrid_jobs WHERE info_hash=$1',h8)
  assert (row['state'],row['provider_id'])==('pending',None)
  # held in the provider's own queue: it waits there as long as it takes, is never sent again,
  # and is adopted when the provider starts it
  await c.execute("UPDATE debrid_jobs SET state='completed' WHERE state NOT IN ('completed','failed','deleted')")
  hq='6'*40
  await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+hq)
  assert (await jobs.claim(c))['info_hash']==hq
  assert await jobs.add_outcome(c,hq,'ambiguous',queued=True)
  row=await c.fetchrow('SELECT state,provider_queued,retry_after>now() later FROM debrid_jobs WHERE info_hash=$1',hq)
  assert (row['state'],row['provider_queued'],row['later'])==('ambiguous',True,True)
  for n in range(jobs.MAX_RECONCILES+3):
   assert await look(hq,queued=True)=='ambiguous',n
  assert await c.fetchval('SELECT attempts FROM debrid_jobs WHERE info_hash=$1',hq)==0
  assert await jobs.claim(c) is None                     # not submitted again
  assert await look(hq,provider_id='STARTED')=='waiting'
  assert not await c.fetchval('SELECT provider_queued FROM debrid_jobs WHERE info_hash=$1',hq)
  await c.execute("UPDATE debrid_jobs SET state='completed' WHERE info_hash=$1",hq)
  for bad in ({'provider_id':'X','absent':True},{'absent':True,'queued':True},{'provider_id':'X','queued':True}):
   try:
    await jobs.reconcile_result(c,h8,**bad)
    raise AssertionError('one look gives one answer')
   except ValueError: pass
  try:
   await jobs.reconcile_result(c,h8,'X',absent=True)
   raise AssertionError('a job cannot be both found and absent')
  except ValueError: pass
  # a slot held by a torrent nobody shares is given back
  await c.execute("UPDATE debrid_jobs SET state='completed' WHERE state NOT IN ('completed','failed','deleted')")
  acct=('torbox','c'*64); hs,hl,hw='5'*40,'4'*40,'3'*40
  for x,pid in ((hs,'STALLED'),(hl,'ALIVE')):
   await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+x,binding=acct)
   assert (await jobs.claim(c,acct))['info_hash']==x and await jobs.provider_added(c,x,pid)
  await jobs.note_progress(c,hs,'STALLED',47.0); await jobs.note_progress(c,hl,'ALIVE',10.0)
  assert await jobs.claim_stalled(c,acct) is None                       # both moved just now
  await c.execute("UPDATE debrid_jobs SET progress_at=now()-interval '3 hours' WHERE info_hash=ANY($1::text[])",[hs,hl])
  await jobs.note_progress(c,hl,'ALIVE',10.5)                           # this one got further: its clock starts again
  await jobs.note_progress(c,hs,'STALLED',47.0)                         # this one did not
  assert await jobs.claim_stalled(c,acct) is None                       # three hours, but nobody is waiting for the slot
  await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+hw,binding=acct)
  assert (await jobs.claim(c,acct))['info_hash']==hw and await jobs.add_outcome(c,hw,'ambiguous',queued=True)
  # forty minutes without moving is not yet given up, unless the provider itself calls it stalled
  await c.execute("UPDATE debrid_jobs SET progress_at=now()-interval '40 minutes' WHERE info_hash=$1",hs)
  assert await jobs.claim_stalled(c,acct) is None
  await jobs.note_progress(c,hs,'STALLED',47.0,2000,True)
  said=await jobs.claim_stalled(c,acct)
  assert said['info_hash']==hs and await c.fetchval("SELECT provider_bytes FROM debrid_jobs WHERE info_hash=$1",hs)==2000
  await c.execute("UPDATE debrid_jobs SET state='waiting',progress_at=now()-interval '3 hours' WHERE info_hash=$1",hs)
  await jobs.note_progress(c,hs,'STALLED',47.0)                         # no longer called stalled; the long rule still holds
  assert await jobs.claim_stalled(c,('torbox','d'*64)) is None          # another account's queue is not this one's
  # the provider has not answered for an hour: its silence is not "no progress"
  await c.execute("UPDATE debrid_jobs SET progress_seen_at=now()-interval '1 hour' WHERE info_hash=$1",hs)
  assert await jobs.claim_stalled(c,acct) is None
  await jobs.note_progress(c,hs,'STALLED',47.0)                         # it answers again, and says the same
  got=await jobs.claim_stalled(c,acct)
  assert (got['info_hash'],got['provider_id'],got['hours'])==(hs,'STALLED',3) and int(got['provider_progress'])==47
  assert await jobs.poll_outcome(c,hs,'STALLED','failed')=='failed'
  assert await jobs.claim_stalled(c,acct) is None                       # the live one stays
  await c.execute("UPDATE debrid_jobs SET state='completed' WHERE info_hash=$1",hw)
  await c.execute("UPDATE debrid_jobs SET progress_at=now()-interval '25 hours' WHERE info_hash=$1",hl)
  assert (await jobs.claim_stalled(c,acct))['info_hash']==hl            # a whole day without moving: given up anyway
  await jobs.poll_outcome(c,hl,'ALIVE','failed')
  # a job removed here while the provider still works on it: taken off there too, once
  await c.execute("UPDATE debrid_jobs SET state='deleted',deleted_previous_state='waiting' WHERE info_hash=$1",hs)
  await c.execute("UPDATE debrid_jobs SET state='deleted',deleted_previous_state='completed' WHERE info_hash=$1",hl)
  gone=await jobs.claim_abandoned(c,acct)
  assert (gone['info_hash'],gone['provider_id'])==(hs,'STALLED')
  assert await jobs.claim_abandoned(c,acct) is None                     # not again within the hour; a finished one never
  await jobs.released(c,hs,'STALLED')
  assert await c.fetchval('SELECT provider_id FROM debrid_jobs WHERE info_hash=$1',hs) is None
  assert await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+hs,binding=acct)==hs
  assert await c.fetchval('SELECT state FROM debrid_jobs WHERE info_hash=$1',hs)=='pending'
  # a download that keeps failing is given up, and says so
  await c.execute("UPDATE debrid_jobs SET state='completed' WHERE state NOT IN ('completed','failed','deleted')")
  h9='9'*40
  await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h9)
  await c.execute("UPDATE debrid_jobs SET state='ready',provider_id='DL',total_bytes=100 WHERE info_hash=$1",h9)
  class Broken(DownloadProvider):
   async def info(self,provider_id,expected_hash=None):
    return {'id':provider_id,'hash':h9,'status':'downloaded','files':[{'id':1,'path':'/a.mkv','bytes':100,'selected':1}],
     'links':['https://files.example/link']}
  def broken(url,output,expected_size,stop=None,**resume): raise OSError('disk full')
  import logging
  seen=[]
  class Catch(logging.Handler):
   def emit(self,record): seen.append(record.getMessage())
  logging.getLogger('tgarr').addHandler(Catch())
  with tempfile.TemporaryDirectory() as root:
   for n in range(jobs.MAX_DOWNLOADS-1):
    assert await debrid_worker.download_once(Pool(),Broken(),root,broken)=='ready',n
    assert await jobs.claim_download(c) is None           # not before its quarter of an hour
    await c.execute("UPDATE debrid_jobs SET retry_after=NULL WHERE info_hash=$1",h9)
   assert await debrid_worker.download_once(Pool(),Broken(),root,broken)=='failed'
  assert await jobs.claim_download(c) is None
  assert len(seen)==jobs.MAX_DOWNLOADS and 'Error)' in seen[0] and 'given up' in seen[-1],seen
  assert not any('files.example' in line or 'a.mkv' in line for line in seen)
  print('PASS: local deduplication, bounded recovery of uncertain adds and failing downloads')
 finally: await c.close()
asyncio.run(main())
