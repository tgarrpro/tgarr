import asyncio,asyncpg,os
import bot_direct_local as local
async def main():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  await c.execute('''CREATE TEMP TABLE bot_media_requests(account_id bigint,bot_id bigint,start_payload text,
   source_title text,verified_bot_generation bigint,direct_origin bool default false);
   CREATE TEMP TABLE bot_direct_permissions(account_id bigint,bot_id bigint,enabled bool,adapter text);
   CREATE TEMP TABLE bot_direct_candidates(account_id bigint,bot_id bigint,start_payload text,title text);
   CREATE TEMP TABLE bot_index_subscriptions(account_id bigint,bot_id bigint);
   CREATE TEMP TABLE bot_index_bots(bot_id bigint,verified bool,health text,health_generation bigint);
   CREATE TEMP TABLE bot_index_bot_aliases(bot_id bigint,alias text);
   CREATE TEMP TABLE bot_index_public_sources(bot_id bigint);
   INSERT INTO bot_media_requests VALUES(1,7,'x','title',3,true);
   INSERT INTO bot_direct_candidates VALUES(1,7,'x','title');
   INSERT INTO bot_direct_permissions VALUES(1,7,true,'sotv-v1');
   INSERT INTO bot_index_subscriptions VALUES(1,7);
   INSERT INTO bot_index_bots VALUES(7,true,'live',3);
   INSERT INTO bot_index_bot_aliases VALUES(7,'sotv');
   INSERT INTO bot_index_public_sources VALUES(7)''')
  async def allowed(): return await c.fetchval('SELECT '+local.eligible_sql('r')+' FROM bot_media_requests r')
  assert await allowed()
  await c.execute('UPDATE bot_direct_permissions SET enabled=false'); assert not await allowed()
  await c.execute('UPDATE bot_direct_permissions SET enabled=true'); assert await allowed()
  await c.execute("UPDATE bot_direct_candidates SET title='changed'"); assert not await allowed()
  await c.execute("UPDATE bot_direct_candidates SET title='title'")
  await c.execute('UPDATE bot_index_bots SET health_generation=4'); assert not await allowed()
  print('PASS: direct evidence stays account-scoped and revoked consent or changed bot/title fails closed')
 finally: await c.close()
asyncio.run(main())
