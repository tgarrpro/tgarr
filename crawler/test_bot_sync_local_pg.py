import asyncio,os,asyncpg,bot_sync
async def main():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  await c.execute('''CREATE TEMP TABLE config(key text PRIMARY KEY,value text,updated_at timestamptz default now());
   CREATE TEMP TABLE bot_index_bots(bot_id bigint PRIMARY KEY,username text,title text,verified bool,health text,directory_version bigint,health_generation bigint,audience text,verification_scope text default 'central',updated_at timestamptz default now());
   CREATE TEMP TABLE bot_index_bot_aliases(alias text PRIMARY KEY,bot_id bigint);
   CREATE TEMP TABLE bot_index_public_sources(bot_id bigint,chat_id bigint,chat_username text,sender_id bigint,sender_username text,source_generation bigint default -1,source_scope text default 'central',PRIMARY KEY(bot_id,chat_id,sender_id));
   CREATE TEMP TABLE bot_index_scan_watermarks(chat_id bigint,sender_id bigint);
   CREATE TEMP TABLE bot_index_jobs(chat_id bigint,sender_id bigint);
   CREATE TEMP TABLE bot_index_resources(bot_id bigint,health text);
   CREATE TEMP TABLE bot_index_origins(bot_id bigint,chat_id bigint,sender_id bigint,central_reported_at timestamptz,central_retry_after timestamptz);
   CREATE TEMP TABLE bot_index_pending_links(chat_id bigint,sender_id bigint,central_reported_at timestamptz,central_retry_after timestamptz);
   INSERT INTO bot_index_bots VALUES (42,'sotv','Bot',true,'live',0,-1,'sfw','local',now());
   INSERT INTO bot_index_bot_aliases VALUES ('sotv',42);
   INSERT INTO bot_index_public_sources VALUES (42,-1,'localgroup',100,'localsender',-1,'local'),(42,-2,'sharedgroup',101,'sharedsender',-1,'local');''')
  def page(v,sources,state='live'):
   item={'id':42,'version':v,'state':state}
   if state=='live': item.update(username='sotv',title='Bot',sources=sources)
   return {'status':'ok','items':[item],'next':v}
  src={'chat_id':-2,'chat_username':'sharedgroup','sender_id':101,'sender_username':'sharedsender','generation':0}
  await bot_sync.apply_page(c,0,page(1,[src]))
  r=await c.fetch('SELECT chat_id,source_scope FROM bot_index_public_sources ORDER BY chat_id')
  assert [(x['chat_id'],x['source_scope']) for x in r]==[(-2,'central'),(-1,'local')]
  await c.execute('INSERT INTO bot_index_scan_watermarks VALUES (-1,100)')
  await bot_sync.apply_page(c,1,page(2,[]))
  assert await c.fetchval('SELECT count(*) FROM bot_index_scan_watermarks WHERE chat_id=-1')==1
  r=await c.fetch('SELECT chat_id,source_scope FROM bot_index_public_sources')
  assert [(x['chat_id'],x['source_scope']) for x in r]==[(-1,'local')]
  await bot_sync.apply_page(c,2,page(3,[],'dead'))
  assert not await c.fetchval('SELECT verified FROM bot_index_bots WHERE bot_id=42')
  assert await c.fetchval("SELECT count(*) FROM bot_index_public_sources WHERE source_scope='local'")==1
  print('PASS: local source survives central promotion/removal; tombstone disables bot')
 finally: await c.close()
asyncio.run(main())
