import asyncio,asyncpg,os
import bot_media_jobs as jobs
async def main():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  await c.execute('''CREATE TEMP TABLE bot_media_requests(id bigserial,account_id bigint,bot_id bigint,start_payload text,
   state text default 'pending',auto_index bool,source_title text,direct_origin bool default false,file_unique_id text,verification_retry_after timestamptz,verification_attempts int default 0,
   media_verified_at timestamptz,verification_request_id bigint,verification_sent_at timestamptz,verified_bot_generation bigint,verified_chat_id bigint,verified_sender_id bigint,
   verified_source_generation bigint,download_state text,updated_at timestamptz,
   UNIQUE(account_id,bot_id,start_payload));
   CREATE TEMP TABLE bot_index_subscriptions(account_id bigint,bot_id bigint);
   CREATE TEMP TABLE bot_index_bots(bot_id bigint,verified bool,health text,health_generation bigint,username text);
   CREATE TEMP TABLE bot_index_resources(bot_id bigint,start_payload text,title text,health text,first_seen_at timestamptz);
   CREATE TEMP TABLE bot_index_origins(bot_id bigint,start_payload text,chat_id bigint,sender_id bigint);
   CREATE TEMP TABLE bot_index_public_sources(bot_id bigint,chat_id bigint,sender_id bigint,source_generation bigint);
   CREATE TEMP TABLE bot_media_bot_backoff(account_id bigint,bot_id bigint,retry_after timestamptz);
   CREATE TEMP TABLE bot_direct_candidates(account_id bigint,bot_id bigint,start_payload text,title text,observed_at timestamptz default now());
   CREATE TEMP TABLE bot_direct_permissions(account_id bigint,bot_id bigint,enabled bool,adapter text);
   CREATE TEMP TABLE bot_index_bot_aliases(bot_id bigint,alias text);
   INSERT INTO bot_index_subscriptions VALUES(1,7); INSERT INTO bot_index_bots VALUES(7,true,'live',1,'sotv'),(8,true,'live',1,'otherbot');
   INSERT INTO bot_index_public_sources VALUES(7,-100,8,1),(8,-200,9,1);
   INSERT INTO bot_index_resources VALUES(7,'old','old','unknown',now()-interval '10 days'),
     (7,'wanted','wanted','unknown',now()),(7,'private','private','unknown',now()),
     (7,'failed-repeat','failed-repeat','unknown',now()),(8,'unsubscribed','unsubscribed','unknown',now()-interval '20 days');
   INSERT INTO bot_index_origins VALUES(7,'old',-100,8),(7,'wanted',-100,8),(7,'failed-repeat',-100,8),(8,'unsubscribed',-200,9);
   INSERT INTO bot_media_requests(account_id,bot_id,start_payload,state,auto_index,verification_attempts,updated_at,verification_retry_after)
     VALUES(1,7,'failed-repeat','skipped',true,2,now(),now()-interval '1 hour');
   INSERT INTO bot_direct_candidates(account_id,bot_id,start_payload,title) VALUES(1,7,'wanted','wanted'),(1,7,'private','private')''')
  job=await jobs.queue_index_candidate(c,1)
  assert await c.fetchval('SELECT start_payload FROM bot_media_requests WHERE id=$1',job)=='wanted'
  job2=await jobs.queue_index_candidate(c,1)
  assert await c.fetchval('SELECT start_payload FROM bot_media_requests WHERE id=$1',job2)=='old'
  assert await jobs.queue_index_candidate(c,1) is None
  await c.execute("UPDATE bot_media_requests SET verification_sent_at=now(),verification_request_id=123 WHERE start_payload='failed-repeat'")
  late=await jobs.queue_index_candidate(c,1)
  assert await c.fetchval('SELECT start_payload FROM bot_media_requests WHERE id=$1',late)=='failed-repeat'
  await c.execute("UPDATE bot_media_requests SET state='skipped',verification_sent_at=NULL WHERE id=$1",late)
  await c.execute('''UPDATE bot_media_requests SET state='skipped' WHERE state='pending';
   INSERT INTO bot_direct_permissions VALUES(1,7,true,'sotv-v1');
   INSERT INTO bot_index_bot_aliases VALUES(7,'sotv');
   INSERT INTO bot_media_requests(account_id,bot_id,start_payload,state,file_unique_id,media_verified_at,verified_bot_generation)
     VALUES(1,7,'prior','ready','valid',now(),1)''')
  await c.execute("""INSERT INTO bot_direct_candidates(account_id,bot_id,start_payload,title)
    VALUES(1,7,'anime-test','系列 5 动漫'),(1,7,'tv-test','系列 5 电视剧')""")
  recognized=await jobs.queue_index_candidate(c,1)
  assert await c.fetchval('SELECT start_payload FROM bot_media_requests WHERE id=$1',recognized)=='tv-test'
  await c.execute("DELETE FROM bot_media_requests WHERE id=$1",recognized)
  await c.execute("DELETE FROM bot_direct_candidates WHERE start_payload IN ('tv-test','anime-test')")
  direct=await jobs.queue_index_candidate(c,1)
  row=await c.fetchrow('SELECT start_payload,direct_origin FROM bot_media_requests WHERE id=$1',direct)
  assert row['start_payload']=='private' and row['direct_origin']
  await c.execute('UPDATE bot_direct_permissions SET enabled=false')
  class Context:
   async def __aenter__(self): return c
   async def __aexit__(self,*args): pass
  class Pool:
   def acquire(self): return Context()
  async def forbidden(*args,**kwargs): raise AssertionError('revoked direct candidate must not contact Telegram')
  assert not await jobs.run_once(Pool(),None,forbidden,1,resolve=forbidden)
  assert await c.fetchval('SELECT state FROM bot_media_requests WHERE id=$1',direct)=='skipped'
  await c.execute("UPDATE bot_direct_permissions SET enabled=true; UPDATE bot_media_requests SET verification_retry_after=now()-interval '1 second' WHERE direct_origin")
  assert await jobs.queue_index_candidate(c,1)==direct
  assert await c.fetchval('SELECT state FROM bot_media_requests WHERE id=$1',direct)=='pending'
  await c.execute("INSERT INTO bot_media_requests(account_id,bot_id,start_payload,state,auto_index,direct_origin) VALUES(1,7,'manual','pending',false,false); INSERT INTO bot_media_bot_backoff VALUES(1,7,now()+interval '1 hour')")
  calls=[]
  async def tracked(*args,**kwargs): calls.append(True); raise AssertionError('cooldown must block all requests')
  assert not await jobs.run_once(Pool(),None,tracked,1,resolve=tracked)
  assert not calls
  assert await c.fetchval("SELECT state FROM bot_media_requests WHERE start_payload='manual'")=='pending'
  await c.execute('''DELETE FROM bot_media_bot_backoff; DELETE FROM bot_media_requests; DELETE FROM bot_direct_candidates;
    INSERT INTO bot_index_subscriptions VALUES(2,7);
    INSERT INTO bot_index_resources(bot_id,start_payload,title,health,first_seen_at)
      SELECT 7,'diverse'||n,'shared','unknown',now() FROM generate_series(1,40) n;
    INSERT INTO bot_index_origins(bot_id,start_payload,chat_id,sender_id)
      SELECT 7,'diverse'||n,-100,8 FROM generate_series(1,40) n''')
  first=await jobs.queue_index_candidate(c,1)
  second=await jobs.queue_index_candidate(c,2)
  first_payload=await c.fetchval('SELECT start_payload FROM bot_media_requests WHERE id=$1',first)
  second_payload=await c.fetchval('SELECT start_payload FROM bot_media_requests WHERE id=$1',second)
  assert first_payload!=second_payload
  print('PASS: prioritized candidates and manual/background cooldown protection')
 finally: await c.close()
asyncio.run(main())
