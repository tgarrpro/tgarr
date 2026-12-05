import asyncio,asyncpg,os
from unittest.mock import patch
import bot_known_source as source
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
    'bot_index_public_sources','bot_index_resources','bot_index_origins','bot_bootstrap_hints'):
   await c.execute('CREATE TEMP TABLE '+table+' (LIKE public.'+table+' INCLUDING ALL)')
  await c.execute('ALTER TABLE bot_index_origins ADD COLUMN IF NOT EXISTS observed_title text')
  await c.execute(source.SCHEMA.replace('CREATE TABLE IF NOT EXISTS','CREATE TEMP TABLE IF NOT EXISTS'))
  await c.execute("""INSERT INTO bot_index_bots(bot_id,username,title,verified,health,verification_scope)
      VALUES(7,'sotv','Test bot',true,'live','local');
    INSERT INTO bot_index_bot_aliases(alias,bot_id) VALUES('sotv',7);
    INSERT INTO bot_index_subscriptions(account_id,bot_id) VALUES(1,7);
    INSERT INTO bot_account_dialogs(account_id,bot_id,username,title) VALUES(1,7,'sotv','Test bot');
    INSERT INTO bot_index_public_sources(bot_id,chat_id,chat_username,sender_id,sender_username,source_scope)
      VALUES(7,-100,'publicgroup',8,'senderbot','local');
    INSERT INTO bot_index_resources(bot_id,start_payload,title) VALUES(7,'abc','Example.Show.S01E02');
    INSERT INTO bot_index_origins(bot_id,start_payload,chat_id,sender_id,message_id,observed_title)
      VALUES(7,'abc',-100,8,9,'Example.Show.S01E02');
    INSERT INTO bot_bootstrap_hints(chat_id,chat_username,sender_id,sender_username,message_id,alias,start_payload,title)
      VALUES(-100,'publicgroup',8,'senderbot',9,'sotv','abc','Example.Show.S01E02')""")
  calls=[]
  async def post(pool,transport,limit,path,payload):
   calls.append((path,payload))
   if path.endswith('/bootstrap'):return {'status':'ok','count':len(payload['entries']),'accepted':'AQ=='}
   if path.endswith('/bootstrap-tasks'):
    return {'status':'ok','tasks':[{'candidate_id':1,'chat_id':-100,'chat_username':'publicgroup',
      'sender_id':8,'sender_username':'senderbot','message_id':9,'alias':'sotv','start':'abc','target_bot_id':7}]}
   if path.endswith('/bootstrap-observations'):return {'status':'ok','count':len(payload['entries'])}
   raise AssertionError('unexpected endpoint')
  pool=Pool(c)
  with patch.object(source,'budgeted_post',post):
   # Existing indexed origins are sufficient even if legacy hints were pruned.
   await c.execute('DELETE FROM bot_bootstrap_hints')
   assert await source.report_once(pool,None,1000,'instance',1)==1
   assert await source.report_once(pool,None,1000,'instance',1)==0
   assert await source.verify_once(pool,None,1000,'instance',1)==1
   assert calls[-1][1]['entries']==[{'candidate_id':1,'target_bot_id':7,'title':'Example.Show.S01E02'}]
   await c.execute("DELETE FROM bot_known_source_sent; UPDATE bot_index_origins SET observed_title='三国演义 第十二集'")
   assert await source.report_once(pool,None,1000,'instance',1)==1
   assert calls[-1][1]['entries'][0]['title']=='三国演义 第十二集'
   await c.execute('DELETE FROM bot_index_subscriptions WHERE account_id=1')
   before=len(calls)
   assert await source.report_once(pool,None,1000,'instance',1)==0
   assert await source.verify_once(pool,None,1000,'instance',1)==0
   assert len(calls)==before
  print('PASS: source bootstrap reports one public source and corroborates from local indexed data only')
 finally:await c.close()
asyncio.run(run())
