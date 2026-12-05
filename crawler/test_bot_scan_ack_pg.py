import asyncio,os,asyncpg
import bot_scan_worker as worker
async def main():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  await c.execute('''CREATE TEMP TABLE bot_index_bots(bot_id bigint,verified boolean,health text,verification_scope text DEFAULT 'central');
   CREATE TEMP TABLE bot_index_resources(bot_id bigint,start_payload text,health text);
   CREATE TEMP TABLE bot_index_public_sources(bot_id bigint,chat_id bigint,sender_id bigint,source_scope text DEFAULT 'central');
   CREATE TEMP TABLE bot_index_origins(bot_id bigint,start_payload text,chat_id bigint,sender_id bigint,central_reported_at timestamptz,central_retry_after timestamptz);
   CREATE TEMP TABLE bot_index_pending_links(chat_id bigint,sender_id bigint,central_reported_at timestamptz,central_retry_after timestamptz);
   INSERT INTO bot_index_bots(bot_id,verified,health) VALUES (1,true,'live'); INSERT INTO bot_index_resources VALUES (1,'a','live');
   INSERT INTO bot_index_public_sources(bot_id,chat_id,sender_id) VALUES (1,-1,2);
   INSERT INTO bot_index_origins VALUES (1,'a',-1,2,NULL,now()+interval '1 day');''')
  worker.MAX_UNREPORTED=1
  assert await worker.backlog_full(c)
  assert await worker.source_has_unacknowledged(c,-1,2)
  await c.execute("UPDATE bot_index_public_sources SET source_scope='local'")
  assert not await worker.backlog_full(c)
  assert not await worker.source_has_unacknowledged(c,-1,2)
  await c.execute("UPDATE bot_index_public_sources SET source_scope='central'")
  assert not await worker.source_has_unacknowledged(c,-9,2)
  await c.execute('UPDATE bot_index_origins SET central_reported_at=now()')
  assert not await worker.backlog_full(c)
  assert not await worker.source_has_unacknowledged(c,-1,2)
  await c.execute("INSERT INTO bot_index_pending_links VALUES (-1,2,NULL,now()+interval '1 day')")
  assert await worker.backlog_full(c)
  assert await worker.source_has_unacknowledged(c,-1,2)
  await c.execute('UPDATE bot_index_pending_links SET central_reported_at=now()')
  assert not await worker.backlog_full(c)
  assert not await worker.source_has_unacknowledged(c,-1,2)
  print('PASS: deferred evidence counts toward backlog and prevents source completion until acknowledged')
 finally: await c.close()
asyncio.run(main())
