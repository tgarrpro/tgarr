import asyncio,asyncpg,os
from unittest.mock import patch
import bot_batch_report as report
import bot_batch_protocol as protocol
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
  for table in ('bot_index_bots','bot_index_subscriptions','bot_account_dialogs','bot_index_public_sources','bot_index_resources','bot_index_origins'):
   await c.execute('CREATE TEMP TABLE '+table+' (LIKE public.'+table+' INCLUDING ALL)')
  await c.execute('ALTER TABLE bot_index_origins ADD COLUMN IF NOT EXISTS observed_title text')
  await c.execute("""INSERT INTO bot_index_bots(bot_id,username,title,verified,health,health_generation,verification_scope)
      VALUES(7,'sotv','Bot',true,'live',5,'central'),(8,'localbot','Private',true,'live',0,'local');
    INSERT INTO bot_index_subscriptions(account_id,bot_id) VALUES(1,7),(1,8);
    INSERT INTO bot_account_dialogs(account_id,bot_id,username,title) VALUES(1,7,'sotv','Bot'),(1,8,'localbot','Private');
    INSERT INTO bot_index_public_sources(bot_id,chat_id,chat_username,sender_id,sender_username,source_generation,source_scope)
      VALUES(7,-100,'publicgroup',9,'senderbot',3,'central'),(8,-101,'othergroup',10,'othersender',0,'local');
    INSERT INTO bot_index_resources(bot_id,start_payload,title) VALUES(7,'abc','Global Title'),(7,'def','Other'),(8,'private','Private');
    INSERT INTO bot_index_origins(bot_id,start_payload,chat_id,sender_id,message_id,observed_title)
      VALUES(7,'abc',-100,9,10,'Message Title'),(7,'def',-100,9,10,'Other'),(8,'private',-101,10,11,'Private')""")
  calls=[];staged={};phase=['stage']
  async def post(pool,transport,limit,path,payload):
   calls.append((path,payload))
   if path.endswith('/attest-many'):
    result=[]
    for b in payload['batches']:
     digest=b['digest'];result.append({'status':'finalized','accepted':'Aw=='} if phase[0]=='confirm' and digest in staged else {'status':'missing'})
    return {'status':'ok','results':result}
   if path.endswith('/stage-many'):
    result=[]
    for b in payload['batches']:
     tuples=[tuple(x[k] for k in ('bot_id','start','chat_id','sender_id','message_id','title')) for x in b['entries']]
     digest=protocol.canonical(tuples)[2];staged[digest]=True;result.append({'status':'pending','digest':digest})
    return {'status':'ok','results':result}
   raise AssertionError('unexpected endpoint')
  pool=Pool(c)
  with patch.object(report,'budgeted_post',post):
   assert await report.report_once(pool,None,100000,'instance',1)==1
   assert await c.fetchval("SELECT count(*) FROM bot_index_origins WHERE bot_id=7 AND central_reported_at IS NULL AND central_retry_after>now()") == 2
   first_payload=next(payload for path,payload in calls if path.endswith('/stage-many'))
   titles=[e['title'] for b in first_payload['batches'] for e in b['entries']]
   assert titles==['Message Title','Other'] and 'Global Title' not in titles and 'Private' not in titles
   await c.execute('UPDATE bot_index_origins SET central_retry_after=NULL')
   phase[0]='confirm'
   assert await report.report_once(pool,None,100000,'instance',1)==2
   assert await c.fetchval("SELECT count(*) FROM bot_index_origins WHERE bot_id=7 AND central_reported_at IS NOT NULL")==2
   assert await c.fetchval("SELECT count(*) FROM bot_index_origins WHERE bot_id=8 AND central_reported_at IS NULL")==1
   assert await report.report_once(pool,None,100000,'instance',1)==0
   await c.execute("UPDATE bot_index_origins SET central_reported_at=NULL WHERE bot_id=7")
   async def revoked(pool,transport,limit,path,payload):
    await c.execute('DELETE FROM bot_index_subscriptions WHERE account_id=1 AND bot_id=7')
    return {'status':'ok','results':[{'status':'finalized','accepted':'Aw=='}]}
   with patch.object(report,'budgeted_post',revoked):
    assert await report.report_once(pool,None,100000,'instance',1)==1
   assert await c.fetchval("SELECT count(*) FROM bot_index_origins WHERE bot_id=7 AND central_reported_at IS NULL")==2
  print('PASS: batch reporting stages public origins, sends digests first, and retains unconfirmed or private data locally')
 finally:await c.close()
asyncio.run(run())
