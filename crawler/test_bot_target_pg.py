import asyncio,asyncpg,os
import bot_target_search as target

class Acquire:
    def __init__(self,conn): self.conn=conn
    async def __aenter__(self): return self.conn
    async def __aexit__(self,*args): pass
class Pool:
    def __init__(self,conn): self.conn=conn
    def acquire(self): return Acquire(self.conn)

async def run():
    conn=await asyncpg.connect(os.environ['DB_DSN'])
    try:
        await conn.execute('''CREATE TEMP TABLE bot_index_bots(bot_id bigint,verified boolean,health text,health_generation bigint);
          CREATE TEMP TABLE bot_index_public_sources(bot_id bigint,chat_id bigint,sender_id bigint,chat_username text,sender_username text);
          CREATE TEMP TABLE bot_index_subscriptions(account_id bigint,bot_id bigint);
          CREATE TEMP TABLE bot_index_bot_aliases(bot_id bigint,alias text);
          CREATE TEMP TABLE bot_media_requests(account_id bigint,bot_id bigint,state text,file_unique_id text,
            media_verified_at timestamptz,verified_bot_generation bigint,verified_chat_id bigint,verified_sender_id bigint,
            source_title text,file_name text);
          INSERT INTO bot_index_bots VALUES(11,true,'live',1),(12,true,'live',1),(13,true,'live',1);
          INSERT INTO bot_index_public_sources VALUES(11,-101,11,'groupa','bota'),(12,-102,12,'groupb','botb'),(13,-103,13,'groupc','botc');
          INSERT INTO bot_index_subscriptions VALUES(1,11),(1,12),(1,13);
          INSERT INTO bot_index_bot_aliases VALUES(11,'bota'),(12,'botb'),(13,'botc');
          INSERT INTO bot_media_requests VALUES(1,11,'ready','a',now(),1,-101,11,'\u4e09\u56fd\u6f14\u4e49 1',NULL),
            (1,11,'ready','b',now(),1,-101,11,'\u4e09\u56fd\u6f14\u4e49 2',NULL),
            (1,12,'ready','c',now(),1,-102,12,'\u4e09\u56fd\u6f14\u4e49 3',NULL),
            (2,13,'ready','d',now(),1,-103,13,'\u4e09\u56fd\u6f14\u4e49 4',NULL)''')
        calls=[]
        async def resolve(client,limited,chat,cn,sender,sn): calls.append(sender); return chat,sender
        async def fetch(*args): return []
        result=await target.search_once(Pool(conn),None,None,1,'三国演义',fetch=fetch,resolve=resolve)
        assert result==0 and calls==[11,12],calls
        print('PASS: real PostgreSQL ranks verified local bots and excludes other accounts')
    finally: await conn.close()
asyncio.run(run())
