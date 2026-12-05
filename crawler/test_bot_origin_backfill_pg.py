import asyncio,asyncpg,os
import bot_origin_backfill as backfill
async def run():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  if os.getenv('TGARR_TEST_SCHEMA_SETUP')=='1':
   import bot_index
   await bot_index.ensure_schema(c)
  for table in ('config','bot_index_bot_aliases','bot_index_resources','bot_index_origins','bot_bootstrap_hints','bot_index_pending_links'):
   await c.execute('CREATE TEMP TABLE '+table+' (LIKE public.'+table+' INCLUDING ALL)')
  await c.execute('ALTER TABLE bot_index_origins ADD COLUMN IF NOT EXISTS observed_title text')
  await c.execute("""INSERT INTO bot_index_bot_aliases(alias,bot_id) VALUES('testbot',7),('testalias',7);
    INSERT INTO bot_index_resources(bot_id,start_payload,title) VALUES(7,'a','Global A'),(7,'b','Global B'),(7,'c','Global C'),(7,'d','Global D');
    INSERT INTO bot_index_origins(bot_id,start_payload,chat_id,sender_id,message_id,central_reported_at)
      VALUES(7,'a',-100,9,1,now()),(7,'b',-100,9,2,now()),(7,'c',-100,9,3,now()),(7,'d',-100,9,4,now());
    INSERT INTO bot_bootstrap_hints(chat_id,chat_username,sender_id,sender_username,message_id,alias,start_payload,title)
      VALUES(-100,'publicgroup',9,'senderbot',1,'testbot','a','Source A'),
            (-100,'publicgroup',9,'senderbot',3,'testbot','c','Version One'),
            (-100,'publicgroup',9,'senderbot',3,'testalias','c','Version Two');
    INSERT INTO bot_index_pending_links(alias,start_payload,title,chat_id,sender_id,message_id)
      VALUES('testbot','d','Source D',-100,9,4)""")
  backfill.BATCH=2
  assert await backfill.run_once(c)==(2,1,False)
  assert await backfill.run_once(c)==(2,1,False)
  assert await backfill.run_once(c)==(0,0,True)
  rows=await c.fetch('SELECT start_payload,observed_title,central_reported_at FROM bot_index_origins ORDER BY start_payload')
  assert [r['observed_title'] for r in rows]==['Source A',None,None,'Source D']
  assert rows[0]['central_reported_at'] is None and rows[1]['central_reported_at'] is not None
  assert await c.fetchval("SELECT value FROM config WHERE key=$1",backfill.CURSOR) is None
  assert await c.fetchval("SELECT value FROM config WHERE key='bot_origin_title_backfill_completed'")=='1'
  assert await c.fetchval("SELECT value::bigint>extract(epoch from now()+interval '6 days') FROM config WHERE key='bot_origin_title_backfill_due_at'")
  print('PASS: legacy titles recover only from matching public evidence; ambiguous messages remain untouched')
 finally:await c.close()
asyncio.run(run())
