import asyncio,asyncpg,os
import bot_target_search as search
import bot_direct_jobs as jobs

async def run():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  await c.execute('''CREATE TEMP TABLE bot_direct_permissions(account_id bigint,bot_id bigint,enabled bool,adapter text);
   CREATE TEMP TABLE bot_index_bots(bot_id bigint,verified bool,health text,health_generation bigint);
   CREATE TEMP TABLE bot_index_subscriptions(account_id bigint,bot_id bigint);
   CREATE TEMP TABLE bot_index_bot_aliases(bot_id bigint,alias text);
   CREATE TEMP TABLE bot_index_public_sources(bot_id bigint);
   CREATE TEMP TABLE bot_media_requests(account_id bigint,bot_id bigint,state text,file_unique_id text,
     media_verified_at timestamptz,verified_bot_generation bigint,source_title text,file_name text);
   INSERT INTO bot_direct_permissions SELECT 1,n,true,'sotv-v1' FROM generate_series(1,4) n;
   INSERT INTO bot_index_bots SELECT n,true,'live',1 FROM generate_series(1,4) n;
   INSERT INTO bot_index_subscriptions SELECT 1,n FROM generate_series(1,4) n;
   INSERT INTO bot_index_bot_aliases SELECT n,'sotv' FROM generate_series(1,4) n;
   INSERT INTO bot_index_public_sources SELECT n FROM generate_series(1,4) n;
   INSERT INTO bot_media_requests VALUES
     (1,1,'ready','x',now(),1,'完全不相关',''),(1,2,'ready','x',now(),1,'完全不相关',''),
     (1,3,'ready','x',now(),1,'三国演义 第1集',''),(1,4,'ready','x',now(),1,'三国演义 第2集',''),
     (1,4,'ready','y',now(),1,'三国演义 第3集','')''')
  selected=[]; original=jobs.enqueue
  async def fake(conn,account,bot,query): selected.append(bot)
  jobs.enqueue=fake
  try: await search.enqueue_authorized_direct(c,1,'三国演义')
  finally: jobs.enqueue=original
  assert selected==[4,3],selected
  print('PASS: match eligibility before top-two selection and rank by verified results')
 finally: await c.close()
asyncio.run(run())
