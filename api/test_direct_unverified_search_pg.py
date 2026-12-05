import asyncio,asyncpg,os,re
import bot_media_api as api
class Ctx:
 def __init__(self,c):self.c=c
 async def __aenter__(self):return self.c
 async def __aexit__(self,*a):pass
class Pool:
 def __init__(self,c):self.c=c
 def acquire(self):return Ctx(self.c)
async def main():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  for table in ('bot_media_requests','bot_index_bots','bot_index_subscriptions','bot_index_bot_aliases',
    'bot_index_public_sources','bot_index_resources','bot_index_origins','bot_direct_candidates','bot_direct_permissions'):
   await c.execute('CREATE TEMP TABLE '+table+' (LIKE public.'+table+' INCLUDING ALL)')
  await c.execute("""INSERT INTO bot_index_bots(bot_id,username,title,verified,health,health_generation,audience)
      VALUES(7,'sotv','sotv',true,'live',5,'sfw');
    INSERT INTO bot_index_subscriptions(account_id,bot_id) VALUES(1,7);
    INSERT INTO bot_index_bot_aliases(alias,bot_id) VALUES('sotv',7);
    INSERT INTO bot_index_public_sources(bot_id,chat_id,chat_username,sender_id,sender_username) VALUES(7,-100,'group',8,'sender');
    INSERT INTO bot_direct_permissions(account_id,bot_id,enabled,adapter) VALUES(1,7,true,'sotv-v1');
    INSERT INTO bot_media_requests(account_id,bot_id,start_payload,state,file_unique_id,media_verified_at,verified_bot_generation)
      VALUES(1,7,'prior','ready','abcdefghijklmnop',now(),5);
    INSERT INTO bot_direct_candidates(account_id,bot_id,start_payload,title,bot_message_id)
      VALUES(1,7,'unverified','Example Show 7',100)""")
  rx=re.compile('never')
  items,_=await api.search(Pool(c),'https://unused',1,'Example',0,'sfw',rx,rx)
  assert len(items)==1 and items[0]['start']=='unverified' and items[0]['direct_origin']
  assert not await c.fetchval("SELECT EXISTS(SELECT 1 FROM bot_media_requests WHERE start_payload='unverified')")
  await c.execute('UPDATE bot_direct_permissions SET enabled=false')
  items,_=await api.search(Pool(c),'https://unused',1,'Example',0,'sfw',rx,rx)
  assert items==[]
  print('PASS: authorized direct candidates appear without individual validation; revocation hides them')
 finally:await c.close()
asyncio.run(main())
