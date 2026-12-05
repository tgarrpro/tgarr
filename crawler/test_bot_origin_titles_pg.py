import asyncio,asyncpg,os
import bot_local_sources
async def run():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  if os.getenv('TGARR_TEST_SCHEMA_SETUP')=='1':
   import bot_index
   await bot_index.ensure_schema(c)
  for t in ('bot_index_bots','bot_index_bot_aliases','bot_index_subscriptions','bot_account_dialogs','bot_index_public_sources','bot_index_resources','bot_index_origins'):
   await c.execute('CREATE TEMP TABLE '+t+' (LIKE public.'+t+' INCLUDING ALL)')
  await c.execute('''ALTER TABLE bot_index_origins ADD COLUMN IF NOT EXISTS observed_title text;
    INSERT INTO bot_index_bots(bot_id,username,title,verified,health,verification_scope) VALUES(7,'testbot','Test',true,'live','central');
    INSERT INTO bot_index_bot_aliases(alias,bot_id) VALUES('testbot',7);
    INSERT INTO bot_index_subscriptions(account_id,bot_id) VALUES(1,7);
    INSERT INTO bot_account_dialogs(account_id,bot_id,username,title) VALUES(1,7,'testbot','Test')''')
  async def observe(title):
   return await bot_local_sources.observe(c,1,-100,'publicgroup',8,'publicsender',77,
      [{'alias':'testbot','start':'payload','title':title}])
  assert await observe('First title')==1
  await c.execute('UPDATE bot_index_origins SET central_reported_at=now(),central_retry_after=now()')
  assert await observe('Updated title')==1
  row=await c.fetchrow('SELECT r.title,o.observed_title,o.central_reported_at,o.central_retry_after FROM bot_index_origins o JOIN bot_index_resources r USING(bot_id,start_payload)')
  assert row['title']=='First title' and row['observed_title']=='Updated title'
  assert row['central_reported_at'] is None and row['central_retry_after'] is None
  print('PASS: public message titles retain their own provenance and edits reset only that origin receipt')
 finally:await c.close()
asyncio.run(run())
