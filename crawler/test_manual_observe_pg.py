import ast,asyncio,asyncpg,os
from types import SimpleNamespace as NS
import bot_manual_harvest as harvest

class Context:
 def __init__(self,c): self.c=c
 async def __aenter__(self): return self.c
 async def __aexit__(self,*args): pass
class Pool:
 def __init__(self,c): self.c=c
 def acquire(self): return Context(self.c)
async def main():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  await c.execute('''CREATE TEMP TABLE bot_direct_harvest_jobs(id bigserial,account_id bigint,bot_id bigint,query text,
   request_message_id bigint,retry_after timestamptz,attempts integer default 0,state text default 'pending',updated_at timestamptz default now());
   CREATE UNIQUE INDEX ON bot_direct_harvest_jobs(account_id,bot_id,request_message_id) WHERE request_message_id IS NOT NULL;
   CREATE TEMP TABLE bot_direct_permissions(account_id bigint,bot_id bigint,enabled bool,adapter text);
   CREATE TEMP TABLE bot_index_bots(bot_id bigint,verified bool,health text,health_generation bigint);
   CREATE TEMP TABLE bot_index_subscriptions(account_id bigint,bot_id bigint);
   CREATE TEMP TABLE bot_index_bot_aliases(bot_id bigint,alias text);
   CREATE TEMP TABLE bot_index_public_sources(bot_id bigint);
   CREATE TEMP TABLE bot_media_requests(account_id bigint,bot_id bigint,state text,file_unique_id text,media_verified_at timestamptz,verified_bot_generation bigint);
   CREATE TEMP TABLE bot_direct_search_jobs(account_id bigint,bot_id bigint,state text,request_message_id bigint);
   CREATE TEMP TABLE bot_direct_candidates(account_id bigint,bot_id bigint,start_payload text,title text,bot_message_id bigint,
    observed_at timestamptz default now(),PRIMARY KEY(account_id,bot_id,start_payload));
   CREATE TEMP TABLE bot_direct_navigation(account_id bigint,bot_id bigint,bot_message_id bigint,has_next bool,has_previous bool,
    page_number integer,page_total integer,observed_at timestamptz default now(),PRIMARY KEY(account_id,bot_id,bot_message_id));
   INSERT INTO bot_direct_permissions VALUES(1,7,true,'sotv-v1');
   INSERT INTO bot_index_bots VALUES(7,true,'live',3);
   INSERT INTO bot_index_subscriptions VALUES(1,7);
   INSERT INTO bot_index_bot_aliases VALUES(7,'sotv');
   INSERT INTO bot_index_public_sources VALUES(7);
   INSERT INTO bot_media_requests VALUES(1,7,'ready','valid',now(),3)''')
  msg=NS(id=101,outgoing=True,from_user=NS(id=1),chat=NS(id=7,type=NS(name='BOT')),text='三国演义')
  assert await harvest.observe_outgoing(Pool(c),1,msg)
  assert not await harvest.observe_outgoing(Pool(c),1,msg)
  await c.execute("INSERT INTO bot_direct_search_jobs VALUES(1,7,'sending',NULL)")
  msg.id=102; assert not await harvest.observe_outgoing(Pool(c),1,msg)
  await c.execute("UPDATE bot_direct_search_jobs SET state='running',request_message_id=102")
  assert not await harvest.observe_outgoing(Pool(c),1,msg)
  await c.execute("DELETE FROM bot_direct_search_jobs; UPDATE bot_direct_permissions SET enabled=false")
  msg.id=103; assert not await harvest.observe_outgoing(Pool(c),1,msg)
  assert await c.fetchval('SELECT count(*) FROM bot_direct_harvest_jobs')==1
  text='三国演义 第1集'
  entity=NS(type=NS(name='TEXT_LINK'),offset=0,length=len(text),url='https://t.me/sotv?start=ep1')
  reply=NS(id=104,outgoing=False,from_user=NS(id=7),chat=NS(id=7,type=NS(name='BOT')),
   text=text,entities=[entity],reply_markup=None)
  assert await harvest.observe_reply(Pool(c),1,reply)==0
  await c.execute('UPDATE bot_direct_permissions SET enabled=true')
  assert await harvest.observe_reply(Pool(c),1,reply)==1
  reply.entities[0].url='https://t.me/sotv?start=ep2'
  assert await harvest.observe_reply(Pool(c),1,reply)==1
  assert await c.fetchval('SELECT count(*) FROM bot_direct_candidates')==2
  await c.execute('UPDATE bot_direct_permissions SET enabled=false')
  reply.entities[0].url='https://t.me/sotv?start=ep3'
  assert await harvest.observe_reply(Pool(c),1,reply)==0
  source=open(harvest.__file__,encoding='utf8').read(); tree=ast.parse(source)
  recovery=next(n.value for n in ast.walk(tree) if isinstance(n,ast.Constant) and isinstance(n.value,str)
   and "state=CASE WHEN attempts<3 THEN 'pending' ELSE 'deferred' END" in n.value)
  await c.execute("UPDATE bot_direct_harvest_jobs SET state='running',attempts=1")
  await c.execute(recovery,1)
  row=await c.fetchrow('SELECT state,retry_after>now() delayed FROM bot_direct_harvest_jobs')
  assert row['state']=='pending' and row['delayed']
  print('PASS: authorized manual searches, deduplication, live/edited pages and consent fencing')
 finally: await c.close()
asyncio.run(main())
