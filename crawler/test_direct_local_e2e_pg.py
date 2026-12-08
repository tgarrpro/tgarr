import asyncio,asyncpg,os,tempfile
from unittest.mock import patch
from types import SimpleNamespace as NS
import bot_media_jobs as jobs
import bot_release_catalog as catalog
import bot_arr,bot_media_download as downloader

class Context:
 def __init__(self,c): self.c=c
 async def __aenter__(self): return self.c
 async def __aexit__(self,*args): pass
class Pool:
 def __init__(self,c): self.c=c
 def acquire(self): return Context(self.c)

async def main():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  if os.getenv('TGARR_TEST_SCHEMA_SETUP')=='1':
   import bot_index
   await bot_index.ensure_schema(c)
   await jobs.ensure_schema(c)
  for table in ('bot_media_requests','bot_index_bots','bot_index_subscriptions','bot_index_bot_aliases',
    'bot_index_public_sources','bot_index_resources','bot_index_origins','bot_direct_candidates',
    'bot_direct_permissions','bot_media_bot_backoff','bot_verified_media_outbox','bot_arr_jobs','series_aliases'):
   await c.execute(f'CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)')
  await c.execute('''ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS direct_origin bool NOT NULL DEFAULT false;
   ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verification_request_id bigint;
   ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verification_sent_at timestamptz;
   CREATE TEMP SEQUENCE direct_test_ids;
   ALTER TABLE bot_media_requests ALTER COLUMN id SET DEFAULT nextval('direct_test_ids');
   INSERT INTO bot_index_bots(bot_id,username,title,verified,health,health_generation,audience)
    VALUES(7,'sotv','sotv',true,'live',5,'sfw');
   INSERT INTO bot_index_subscriptions(account_id,bot_id) VALUES(1,7);
   INSERT INTO bot_index_bot_aliases(alias,bot_id) VALUES('sotv',7);
   INSERT INTO bot_index_public_sources(bot_id,chat_id,chat_username,sender_id,sender_username)
    VALUES(7,-100,'testgroup',8,'testsender');
   INSERT INTO bot_direct_permissions(account_id,bot_id,enabled,adapter) VALUES(1,7,true,'sotv-v1');
   INSERT INTO bot_media_requests(account_id,bot_id,start_payload,state,file_unique_id,media_verified_at,verified_bot_generation)
    VALUES(1,7,'prior','ready','abcdefghijklmnop',now(),5);
   INSERT INTO bot_direct_candidates(account_id,bot_id,start_payload,title,bot_message_id)
    VALUES(1,7,'direct1','Sample.Show.S01E01.1080p',101)''')
  pool=Pool(c); ident=await jobs.queue_index_candidate(c,1)
  assert await c.fetchval('SELECT direct_origin FROM bot_media_requests WHERE id=$1',ident)
  for outcome in ('exception_DailyBudgetExhausted','exception_FloodWait','recent_outgoing','awaiting_reply'):
   async def quota_deferred(*args,**kwargs):
    kwargs['trace'](outcome)
    return None
   with patch.object(jobs.bot_media,'resolve',quota_deferred):
    assert await jobs.run_once(pool,None,None,1,resolve=quota_deferred)
   deferred=await c.fetchrow('SELECT state,verification_attempts FROM bot_media_requests WHERE id=$1',ident)
   assert deferred['state']=='skipped' and deferred['verification_attempts']==0
   assert await c.fetchval('SELECT count(*) FROM bot_media_bot_backoff')==0
   await c.execute("UPDATE bot_media_requests SET state='pending' WHERE id=$1",ident)
  async def bot_timeout(*args,**kwargs):
   await kwargs['on_sent'](123)
   kwargs['trace']('timeout')
   return None
  with patch.object(jobs.bot_media,'resolve',bot_timeout):
   assert await jobs.run_once(pool,None,None,1,resolve=bot_timeout)
  assert await c.fetchval('SELECT verification_attempts FROM bot_media_requests WHERE id=$1',ident)==1
  assert await c.fetchval('SELECT verification_request_id FROM bot_media_requests WHERE id=$1',ident)==123
  assert await c.fetchval('SELECT consecutive_failures FROM bot_media_bot_backoff')==1
  await c.execute("UPDATE bot_media_requests SET verification_retry_after=now()+interval '2 hours' WHERE id=$1",ident)
  late=NS(id=124,chat=NS(id=7,type=NS(name='BOT')),from_user=NS(id=7),outgoing=False,
          reply_to_message_id=123,video=NS(file_name='episode.mp4'),document=None)
  assert not await jobs.observe_late_reply(pool,2,late)
  late.from_user.id=8
  assert not await jobs.observe_late_reply(pool,1,late)
  late.from_user.id=7
  assert await jobs.observe_late_reply(pool,1,late)
  assert await c.fetchval('SELECT verification_retry_after<=now() FROM bot_media_requests WHERE id=$1',ident)
  assert await c.fetchval('SELECT state FROM bot_media_requests WHERE id=$1',ident)=='skipped'
  await c.execute('DELETE FROM bot_media_bot_backoff')
  await c.execute("UPDATE bot_media_requests SET state='pending' WHERE id=$1",ident)
  async def retry_prior(*args,**kwargs):
   assert kwargs['prior_request_id']==123
   kwargs['trace']('awaiting_reply')
   return None
  with patch.object(jobs.bot_media,'resolve',retry_prior):
   assert await jobs.run_once(pool,None,None,1,resolve=retry_prior)
  assert await c.fetchval('SELECT consecutive_failures FROM bot_media_bot_backoff') is None
  await c.execute("UPDATE bot_media_requests SET state='pending' WHERE id=$1",ident)
  media=NS(file_name='Sample.Show.S01E01.1080p.mp4',file_size=3,mime_type='video/mp4',file_unique_id='abcdefghijklmnop')
  message=NS(id=88,video=media,chat=NS(id=7),from_user=NS(id=7))
  async def resolve(*args,**kwargs): return message
  await c.execute("INSERT INTO bot_media_bot_backoff(account_id,bot_id,consecutive_failures,retry_after) VALUES(1,7,3,now()+interval '1 hour')")
  assert await jobs.runnable_count(c,1)==0
  assert not await jobs.run_once(pool,None,None,1,resolve=resolve)
  assert await c.fetchval('SELECT state FROM bot_media_requests WHERE id=$1',ident)=='pending'
  await c.execute('DELETE FROM bot_media_bot_backoff')
  assert await jobs.runnable_count(c,1)==1
  assert await jobs.run_once(pool,None,None,1,resolve=resolve)
  row=await c.fetchrow('SELECT state,release_guid,verified_bot_generation,download_state,local_path FROM bot_media_requests WHERE id=$1',ident)
  assert row['state']=='ready' and row['verified_bot_generation']==5 and row['release_guid']
  assert row['download_state'] is None and row['local_path'] is None
  await c.execute("""INSERT INTO bot_direct_candidates(account_id,bot_id,start_payload,title,bot_message_id)
    VALUES(1,7,'bare1','三国演义 58 电视剧',103);
    INSERT INTO bot_media_requests(account_id,bot_id,start_payload,source_title,state,auto_index,direct_origin)
    VALUES(1,7,'bare1','三国演义 58 电视剧','pending',true,true)""")
  bare_id=await c.fetchval("SELECT id FROM bot_media_requests WHERE start_payload='bare1'")
  bare_media=NS(file_name='58.mp4',file_size=3,mime_type='video/mp4',file_unique_id='abcdefghijklmnop',width=704,height=534)
  async def resolve_bare(*args,**kwargs): return NS(id=90,video=bare_media,chat=NS(id=7),from_user=NS(id=7))
  assert await jobs.run_once(pool,None,None,1,resolve=resolve_bare)
  bare=await c.fetchrow('SELECT state,release_category,release_season,release_episode,download_state FROM bot_media_requests WHERE id=$1',bare_id)
  # the file is called 58.mp4: the frame size Telegram reports is the only thing that says how good it is
  assert await c.fetchval('SELECT release_quality FROM bot_media_requests WHERE id=$1',bare_id)=='480p'
  assert await c.fetchval('SELECT release_quality FROM bot_media_requests WHERE id=$1',ident)=='1080p'
  assert (bare['state'],bare['release_category'],bare['release_season'],bare['release_episode'],bare['download_state'])==('ready','tv',1,58,None)
  await c.execute("INSERT INTO series_aliases(alias_text,canonical_title,kind) VALUES($1,'Romance of Three Kingdoms','tv')",'\u4e09\u56fd\u6f14\u4e49')
  assert await downloader._arr_filename(pool,1,bare_id,'58.mp4')=='Romance of Three Kingdoms.S01E58.mp4'
  assert await c.fetchval('SELECT count(*) FROM bot_verified_media_outbox')==0
  items=await catalog.list_verified(pool,1,q='Sample.Show',audience='any')
  assert len(items)==1 and items[0]['id']==ident
  await c.execute("UPDATE bot_direct_candidates SET title='Sample.Show.S01E01.1080p.NEW' WHERE start_payload='direct1'")
  assert not await catalog.list_verified(pool,1,q='Sample.Show',audience='any')
  await c.execute("UPDATE bot_media_requests SET updated_at=now()-interval '2 hours' WHERE id=$1",ident)
  assert await jobs.queue_index_candidate(c,1)==ident
  changed=await c.fetchrow('SELECT state,source_title FROM bot_media_requests WHERE id=$1',ident)
  assert changed['state']=='pending' and changed['source_title'].endswith('.NEW')
  await c.execute("UPDATE bot_direct_candidates SET title='Sample.Show.S01E01.1080p' WHERE start_payload='direct1'")
  await c.execute("UPDATE bot_media_requests SET source_title='Sample.Show.S01E01.1080p' WHERE id=$1",ident)
  assert await jobs.run_once(pool,None,None,1,resolve=resolve)
  await c.execute('UPDATE bot_direct_permissions SET enabled=false')
  assert not await catalog.list_verified(pool,1,q='Sample.Show',audience='any')
  assert not await bot_arr.enqueue(c,1,ident,row['release_guid'],'tv')
  await c.execute('UPDATE bot_direct_permissions SET enabled=true')
  assert await bot_arr.enqueue(c,1,ident,row['release_guid'],'tv')
  class Client:
   async def get_me(self): return NS(id=1)
   async def get_messages(self,bot,mid): return message
   async def download_media(self,msg,file_name):
    with open(file_name,'wb') as f: f.write(b'abc')
    return file_name
  async def limited(method,fn,**kwargs): return await fn()
  os.environ['TGARR_ARR_GID']=str(os.getgid())
  with tempfile.TemporaryDirectory(prefix='tgarr-direct-test-') as root:
   assert await downloader.run_once(pool,Client(),limited,1,root=root,resolve=resolve)
   out=await c.fetchrow('SELECT state,output_path FROM bot_arr_jobs WHERE request_id=$1',ident)
   assert out['state']=='completed' and open(out['output_path'],'rb').read()==b'abc'
   await c.execute('''INSERT INTO bot_direct_candidates(account_id,bot_id,start_payload,title,bot_message_id)
      VALUES(1,7,'direct2','Sample.Show.S01E02.1080p',102)''')
   ident2=await jobs.queue_index_candidate(c,1)
   media2=NS(file_name='Sample.Show.S01E02.1080p.mp4',file_size=3,mime_type='video/mp4',file_unique_id='abcdefghijklmnop')
   message2=NS(id=89,video=media2,chat=NS(id=7),from_user=NS(id=7))
   async def resolve2(*args,**kwargs): return message2
   assert await jobs.run_once(pool,None,None,1,resolve=resolve2)
   guid2=await c.fetchval('SELECT release_guid FROM bot_media_requests WHERE id=$1',ident2)
   assert await bot_arr.enqueue(c,1,ident2,guid2,'tv')
   class RevokingClient(Client):
    async def get_messages(self,bot,mid): return message2
    async def download_media(self,msg,file_name):
     await c.execute('UPDATE bot_direct_permissions SET enabled=false')
     with open(file_name,'wb') as f: f.write(b'abc')
     return file_name
   assert await downloader.run_once(pool,RevokingClient(),limited,1,root=root,resolve=resolve2)
   state=await c.fetchval('SELECT state FROM bot_arr_jobs WHERE request_id=$1',ident2)
   assert state=='failed'
   target=os.path.join(root,'tgarr','Sample.Show.S01E02.1080p.tgarr-'+guid2,'Sample.Show.S01E02.1080p.mp4')
   assert not os.path.exists(target)
   await c.execute("UPDATE bot_direct_permissions SET enabled=true")
   await c.execute("""INSERT INTO bot_direct_candidates(account_id,bot_id,start_payload,title,bot_message_id)
     VALUES(1,7,'direct3','Sample.Show.S01E03.1080p',104);
     INSERT INTO bot_media_requests(account_id,bot_id,start_payload,source_title,state,direct_origin,release_guid)
     VALUES(1,7,'direct3','Sample.Show.S01E03.1080p','skipped',true,'12345678-1234-4234-8234-123456789abc')""")
   ident3=await c.fetchval("SELECT id FROM bot_media_requests WHERE start_payload='direct3'")
   guid3='12345678-1234-4234-8234-123456789abc'
   assert not await bot_arr.enqueue(c,1,ident3,guid3,'tv')
   assert await bot_arr.enqueue(c,1,ident3,guid3,'tv',allow_unresolved=True)
   assert not await downloader.run_once(pool,Client(),limited,1,root=root,resolve=resolve2)
   assert await c.fetchval('SELECT download_state FROM bot_media_requests WHERE id=$1',ident3)=='pending'
   async def defer_download(*args,**kwargs):
    kwargs['trace']('exception_FloodWait')
    return None
   with patch.object(jobs.bot_media,'resolve',defer_download):
    assert await jobs.run_once(pool,None,None,1,resolve=defer_download)
    assert not await jobs.run_once(pool,None,None,1,resolve=defer_download)
   assert await c.fetchval('SELECT state FROM bot_media_requests WHERE id=$1',ident3)=='pending'
   assert await c.fetchval('SELECT verification_retry_after>now() FROM bot_media_requests WHERE id=$1',ident3)
   await c.execute('UPDATE bot_media_requests SET verification_retry_after=now() WHERE id=$1',ident3)
   media3=NS(file_name='Sample.Show.S01E03.1080p.mp4',file_size=3,mime_type='video/mp4',file_unique_id='abcdefghijklmnop')
   message3=NS(id=91,video=media3,chat=NS(id=7),from_user=NS(id=7))
   async def resolve3(*args,**kwargs): return message3
   assert await jobs.run_once(pool,None,None,1,resolve=resolve3)
   state3=await c.fetchrow('SELECT state,download_state,verified_bot_generation,release_guid FROM bot_media_requests WHERE id=$1',ident3)
   assert state3['state']=='ready' and state3['download_state']=='pending',dict(state3)
   class ThirdClient(Client):
    async def get_messages(self,bot,mid): return message3
   assert await downloader.run_once(pool,ThirdClient(),limited,1,root=root,resolve=resolve3)
   result=await c.fetchrow('SELECT state,output_path FROM bot_arr_jobs WHERE request_id=$1',ident3)
   assert result['state']=='completed' and open(result['output_path'],'rb').read()==b'abc'
   await c.execute("""INSERT INTO bot_index_resources(bot_id,start_payload,title) VALUES(7,'public4','Sample.Show.S01E04.1080p');
     INSERT INTO bot_index_origins(bot_id,start_payload,chat_id,sender_id,message_id) VALUES(7,'public4',-100,8,105);
     INSERT INTO bot_media_requests(account_id,bot_id,start_payload,source_title,state,release_guid)
     VALUES(1,7,'public4','Sample.Show.S01E04.1080p','skipped','12345678-1234-4234-8234-123456789abd')""")
   ident4=await c.fetchval("SELECT id FROM bot_media_requests WHERE start_payload='public4'")
   guid4='12345678-1234-4234-8234-123456789abd'
   assert await bot_arr.enqueue(c,1,ident4,guid4,'tv',allow_unresolved=True)
   media4=NS(file_name='Sample.Show.S01E04.1080p.mp4',file_size=3,mime_type='video/mp4',file_unique_id='abcdefghijklmnop')
   message4=NS(id=92,video=media4,chat=NS(id=7),from_user=NS(id=7))
   async def resolve4(*args,**kwargs): return message4
   assert await jobs.run_once(pool,None,None,1,resolve=resolve4)
   class FourthClient(Client):
    async def get_messages(self,bot,mid): return message4
   assert await downloader.run_once(pool,FourthClient(),limited,1,root=root,resolve=resolve4)
   assert await c.fetchval('SELECT state FROM bot_arr_jobs WHERE request_id=$1',ident4)=='completed'
   await c.execute("""INSERT INTO bot_index_resources(bot_id,start_payload,title) VALUES(7,'public5','Sample.Show.S01E05.1080p');
     INSERT INTO bot_index_origins(bot_id,start_payload,chat_id,sender_id,message_id) VALUES(7,'public5',-100,8,106);
     INSERT INTO bot_media_requests(account_id,bot_id,start_payload,source_title,state,release_guid)
     VALUES(1,7,'public5','Sample.Show.S01E05.1080p','skipped','12345678-1234-4234-8234-123456789abe')""")
   ident5=await c.fetchval("SELECT id FROM bot_media_requests WHERE start_payload='public5'")
   assert await bot_arr.enqueue(c,1,ident5,'12345678-1234-4234-8234-123456789abe','tv',allow_unresolved=True)
   await c.execute("UPDATE bot_index_resources SET health='dead' WHERE bot_id=7 AND start_payload='public5'")
   assert not await jobs.run_once(pool,None,None,1,resolve=resolve4)
   assert await c.fetchval('SELECT state FROM bot_media_requests WHERE id=$1',ident5)=='skipped'
   assert not await downloader.run_once(pool,FourthClient(),limited,1,root=root,resolve=resolve4)
   assert await c.fetchval('SELECT state FROM bot_arr_jobs WHERE request_id=$1',ident5)=='failed'
   await c.execute("""INSERT INTO bot_direct_candidates(account_id,bot_id,start_payload,title,bot_message_id)
     VALUES(1,7,'direct6','Sample.Show.S01E06.1080p',107);
     INSERT INTO bot_media_requests(account_id,bot_id,start_payload,source_title,state,direct_origin,release_guid)
     VALUES(1,7,'direct6','Sample.Show.S01E06.1080p','skipped',true,'12345678-1234-4234-8234-123456789abf')""")
   ident6=await c.fetchval("SELECT id FROM bot_media_requests WHERE start_payload='direct6'")
   assert await bot_arr.enqueue(c,1,ident6,'12345678-1234-4234-8234-123456789abf','tv',allow_unresolved=True)
   await c.execute('UPDATE bot_direct_permissions SET enabled=false')
   assert not await jobs.run_once(pool,None,None,1,resolve=resolve4)
   assert await c.fetchval('SELECT state FROM bot_media_requests WHERE id=$1',ident6)=='skipped'
   assert not await downloader.run_once(pool,FourthClient(),limited,1,root=root,resolve=resolve4)
   assert await c.fetchval('SELECT state FROM bot_arr_jobs WHERE request_id=$1',ident6)=='failed'
  await c.execute('UPDATE bot_direct_permissions SET enabled=false')
  assert all(item['id'] not in (ident,ident2,ident3) for item in await catalog.list_verified(pool,1,q='Sample.Show',audience='any'))
  print('PASS: direct and public candidates resolve only on demand; download and revocation checks pass')
 finally: await c.close()
asyncio.run(main())
