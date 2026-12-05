import asyncio,asyncpg,os
from unittest.mock import patch,AsyncMock
import bot_known_identity as identity
class Acquire:
 def __init__(self,c):self.c=c
 async def __aenter__(self):return self.c
 async def __aexit__(self,*args):pass
class Pool:
 def __init__(self,c):self.c=c
 def acquire(self):return Acquire(self.c)
async def run():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  if os.getenv('TGARR_TEST_SCHEMA_SETUP')=='1':
   import bot_index
   await bot_index.ensure_schema(c)
  for table in ('config','bot_index_bots','bot_index_bot_aliases','bot_index_subscriptions','bot_account_dialogs',
    'bot_index_public_sources','bot_index_resources','bot_index_origins'):
   await c.execute('CREATE TEMP TABLE '+table+' (LIKE public.'+table+' INCLUDING ALL)')
  await c.execute('ALTER TABLE bot_index_origins ADD COLUMN IF NOT EXISTS observed_title text')
  await c.execute(identity.SCHEMA.replace('CREATE TABLE IF NOT EXISTS','CREATE TEMP TABLE IF NOT EXISTS'))
  await c.execute("""INSERT INTO bot_index_bots(bot_id,username,title,verified,health,verification_scope)
      VALUES(7,'sotv','Test bot',true,'live','local'),(8,'privatebot','Private',true,'live','local');
    INSERT INTO bot_index_bot_aliases(alias,bot_id) VALUES('sotv',7),('privatebot',8);
    INSERT INTO bot_index_subscriptions(account_id,bot_id) VALUES(1,7),(1,8);
    INSERT INTO bot_account_dialogs(account_id,bot_id,username,title) VALUES(1,7,'sotv','Test bot'),(1,8,'privatebot','Private');
    INSERT INTO bot_index_public_sources(bot_id,chat_id,chat_username,sender_id,sender_username,source_scope)
      VALUES(7,-100,'publicgroup',9,'senderbot','local');
    INSERT INTO bot_index_resources(bot_id,start_payload,title) VALUES(7,'abc','Example.Show.S01E02');
    INSERT INTO bot_index_origins(bot_id,start_payload,chat_id,sender_id,message_id,observed_title)
      VALUES(7,'abc',-100,9,10,'Example.Show.S01E02')""")
  calls=[]
  async def post(pool,transport,limit,path,payload):
   calls.append((path,payload))
   if path.endswith('/identity-tasks'):
    assert payload['aliases']==['sotv']
    return {'status':'ok','aliases':['sotv']}
   if path.endswith('/identity-observations'):
    assert payload['entries']==[{'alias':'sotv','bot_id':7,'title':'Test bot'}]
    return {'status':'ok','count':1}
   raise AssertionError('unexpected endpoint')
  pool=Pool(c)
  with patch.object(identity,'ensure_schema',AsyncMock()),patch.object(identity.bot_batch_capability,'available',AsyncMock(return_value=True)),patch.object(identity,'budgeted_post',post):
   assert await identity.run_once(pool,None,1000,'instance',1)==1
   assert await c.fetchval('SELECT count(*) FROM bot_known_identity_outbox')==0
   await c.execute('DELETE FROM bot_index_subscriptions WHERE account_id=1')
   before=len(calls)
   assert await identity.run_once(pool,None,1000,'instance',1)==0
   assert len(calls)==before
  print('PASS: identity verification reuses subscribed public-source dialogs and excludes private bots')
 finally:await c.close()
asyncio.run(run())
