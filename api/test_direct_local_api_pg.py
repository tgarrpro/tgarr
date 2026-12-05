import asyncio,asyncpg,os
from starlette.requests import Request
import main,bot_target_queue

class Context:
 def __init__(self,c): self.c=c
 async def __aenter__(self): return self.c
 async def __aexit__(self,*args): pass
class Pool:
 def __init__(self,c): self.c=c
 def acquire(self): return Context(self.c)
async def constant(value): return value
async def noop(*args,**kwargs): return None

async def test():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  for table in ('bot_media_requests','bot_index_bots','bot_index_subscriptions','bot_index_bot_aliases',
    'bot_index_public_sources','bot_index_resources','bot_index_origins','bot_direct_candidates',
    'bot_direct_permissions','bot_account_dialogs','favorites','releases','messages','channels','config','series_aliases'):
   await c.execute(f'CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)')
  await c.execute('''ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS direct_origin bool NOT NULL DEFAULT false;
   INSERT INTO bot_index_bots(bot_id,username,title,verified,health,health_generation,audience)
    VALUES(7,'sotv','sotv',true,'live',5,'sfw');
   INSERT INTO bot_index_subscriptions(account_id,bot_id) VALUES(1,7);
   INSERT INTO bot_index_bot_aliases(alias,bot_id) VALUES('sotv',7);
   INSERT INTO bot_index_public_sources(bot_id,chat_id,chat_username,sender_id,sender_username)
    VALUES(7,-100,'testgroup',8,'testsender');
   INSERT INTO bot_direct_permissions(account_id,bot_id,enabled,adapter) VALUES(1,7,true,'sotv-v1');
   INSERT INTO bot_account_dialogs(account_id,bot_id,username,title) VALUES(1,7,'sotv','sotv');
   INSERT INTO bot_direct_candidates(account_id,bot_id,start_payload,title,bot_message_id)
    VALUES(1,7,'direct1','Sample.Show.S01E01.1080p',101);
   INSERT INTO bot_media_requests(id,account_id,bot_id,start_payload,source_title,source_audience,direct_origin,
    state,file_unique_id,file_name,file_size,media_verified_at,verified_bot_generation,release_guid,
    release_category,release_season,release_episode,release_quality)
    VALUES(17,1,7,'direct1','Sample.Show.S01E01.1080p','sfw',true,'ready','abcdefghijklmnop',
    'Sample.Show.S01E01.1080p.mp4',1000,now(),5,'11111111-2222-4333-8444-555555555555','tv',1,1,'1080p')''')
  main.db_pool=Pool(c); main._me_id=lambda:1; main._signed_in=lambda:True
  main._aud_default=lambda:constant('sfw'); main._is_nsfw_enabled=lambda:constant(False)
  main._get_my_dc=lambda:constant(1); main._refresh_series_aliases=noop
  main._version_pref=lambda:constant('quality'); main.login.session_exists=lambda:True
  main._usenet_system_html=lambda:constant('')
  main._expand_inbound_query=lambda q:[q]; bot_target_queue.enqueue=noop
  page=await main.page_search(q='Sample.Show',scope='bots',after=0)
  assert b'Sample.Show.S01E01.1080p' in page.body
  scope={'type':'http','scheme':'http','server':('127.0.0.1',8088),'path':'/newznab/api',
   'root_path':'','query_string':b'','headers':[],'client':('127.0.0.1',1234),'method':'GET'}
  req=Request(scope); guid='11111111-2222-4333-8444-555555555555'
  async def feed(): return await main.newznab_api(req,t='tvsearch',q='Sample.Show',season=1,ep=1,
   imdbid=None,tmdbid=None,tvdbid=None,cat=None,limit=100,offset=0,apikey='tgarr',id=None)
  assert guid.encode() in (await feed()).body
  assert (await main._handle_grab(guid)).status_code==200
  videos=await main.page_videos(q='Sample.Show',min_mb=0,limit=120,offset=0,aud=None,local=0,fav=0,sort='new',src=None)
  releases=await main.page_releases(q='Sample.Show',cat='tv',view='grid',limit=120,offset=0,min_mb=0,aud=None,work=None,sort='new')
  assert b'/bot-media/watch/17' in videos.body and b'/bot-media/watch/17' in releases.body
  import bot_catalog
  bot=(await bot_catalog.list_dialogs(Pool(c),1))[0]
  assert bot['files']==1 and bot['links']==1
  assert (await main.page_system()).status_code==200
  await c.execute('UPDATE bot_direct_permissions SET enabled=false')
  assert guid.encode() not in (await feed()).body
  assert b'Sample.Show.S01E01.1080p' not in (await main.page_search(q='Sample.Show',scope='bots',after=0)).body
  assert (await main._handle_grab(guid)).status_code==404
  videos=await main.page_videos(q='Sample.Show',min_mb=0,limit=120,offset=0,aud=None,local=0,fav=0,sort='new',src=None)
  releases=await main.page_releases(q='Sample.Show',cat='tv',view='grid',limit=120,offset=0,min_mb=0,aud=None,work=None,sort='new')
  assert b'/bot-media/watch/17' not in videos.body and b'/bot-media/watch/17' not in releases.body
  bot=(await bot_catalog.list_dialogs(Pool(c),1))[0]
  assert bot['files']==0 and bot['links']==0
  print('PASS: direct-only local search, Newznab and NZB; revoked consent hides all')
 finally: await c.close()
asyncio.run(test())
