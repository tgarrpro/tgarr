import asyncio,asyncpg,os
from types import SimpleNamespace as NS
from datetime import datetime,timezone,timedelta
import bot_manual_harvest_test as harvest

class Acquire:
    def __init__(self,conn): self.conn=conn
    async def __aenter__(self): return self.conn
    async def __aexit__(self,*args): pass
class Pool:
    def __init__(self,conn): self.conn=conn
    def acquire(self): return Acquire(self.conn)
class Client:
    async def get_me(self): return NS(id=1)
    async def get_users(self,name): return NS(id=7,is_bot=True)

async def run():
    conn=await asyncpg.connect(os.environ['DB_DSN'])
    try:
        await conn.execute('''CREATE TEMP TABLE bot_direct_permissions(account_id bigint,bot_id bigint,enabled boolean,adapter text);
          CREATE TEMP TABLE bot_media_bot_backoff(account_id bigint,bot_id bigint,retry_after timestamptz);
          CREATE TEMP TABLE bot_index_bots(bot_id bigint,username text,verified boolean,health text,health_generation bigint);
          CREATE TEMP TABLE bot_index_subscriptions(account_id bigint,bot_id bigint);
          CREATE TEMP TABLE bot_index_bot_aliases(bot_id bigint,alias text);
          CREATE TEMP TABLE bot_index_public_sources(bot_id bigint);
          CREATE TEMP TABLE bot_media_requests(account_id bigint,bot_id bigint,state text,file_unique_id text,
            media_verified_at timestamptz,verified_bot_generation bigint);
          CREATE TEMP TABLE bot_direct_candidates(account_id bigint,bot_id bigint,start_payload text,title text,
            bot_message_id bigint,observed_at timestamptz default now(),primary key(account_id,bot_id,start_payload));
          CREATE TEMP TABLE bot_direct_navigation(account_id bigint,bot_id bigint,bot_message_id bigint,
            has_next boolean,has_previous boolean,page_number integer,page_total integer,
            observed_at timestamptz default now(),primary key(account_id,bot_id,bot_message_id));
          INSERT INTO bot_index_bots VALUES(7,'sotv',true,'live',1);
          INSERT INTO bot_index_subscriptions VALUES(1,7);
          INSERT INTO bot_index_bot_aliases VALUES(7,'sotv');
          INSERT INTO bot_index_public_sources VALUES(7);
          INSERT INTO bot_media_requests VALUES(1,7,'ready','uid',now(),1)''')
        text='三国演义 60 电视剧'
        entity=NS(type=NS(name='TEXT_LINK'),offset=0,length=len(text),url='https://t.me/sotv?start=abc')
        msg=NS(id=55,chat=NS(id=7),from_user=NS(id=7),text=text,entities=[entity])
        calls=[]
        async def limited(_method,fn,**kwargs): return await fn()
        async def history(client,bot): calls.append(bot); return [msg]
        pool=Pool(conn); client=Client()
        assert await harvest.harvest_once(pool,client,limited,1,7,'三国演义',history=history)==0 and not calls
        await conn.execute("INSERT INTO bot_direct_permissions VALUES(1,7,true,'sotv-v1')")
        assert await harvest.harvest_once(pool,client,limited,1,7,'三国演义',history=history)==1
        assert await conn.fetchval('SELECT count(*) FROM bot_direct_candidates WHERE account_id=1 AND bot_id=7')==1
        assert await harvest.harvest_once(pool,client,limited,2,7,'三国演义',history=history)==0
        await conn.execute('''ALTER TABLE bot_media_requests ADD COLUMN start_payload text;
          ALTER TABLE bot_media_requests ADD COLUMN auto_index boolean;
          ALTER TABLE bot_media_requests ADD COLUMN verification_request_id bigint;
          ALTER TABLE bot_media_requests ADD COLUMN verification_sent_at timestamptz;
          ALTER TABLE bot_media_requests ADD COLUMN verification_retry_after timestamptz;
          INSERT INTO bot_media_requests(account_id,bot_id,state,start_payload,auto_index)
            VALUES(1,7,'skipped','abc',true)''')
        sent=NS(id=70,chat=NS(id=7),from_user=NS(id=1),outgoing=True,text='/start abc',
                date=datetime.now(timezone.utc)-timedelta(minutes=10))
        file=NS(id=71,chat=NS(id=7),from_user=NS(id=7),reply_to_message_id=70,
                video=NS(file_name='episode.mp4'),document=None)
        async def history_file(client,bot): calls.append(bot); return [file,sent]
        await conn.execute("INSERT INTO bot_media_bot_backoff VALUES(1,7,now()+interval '1 hour')")
        calls.clear()
        assert await harvest.harvest_once(pool,client,limited,1,7,None,history=history_file)==0 and not calls
        await conn.execute('DELETE FROM bot_media_bot_backoff')
        assert await harvest.harvest_once(pool,client,limited,1,7,None,history=history_file)==0
        assert await conn.fetchval("SELECT verification_request_id FROM bot_media_requests WHERE start_payload='abc'")==70
        assert await conn.fetchval("SELECT verification_retry_after<=now() FROM bot_media_requests WHERE start_payload='abc'")
        print('PASS: explicit consent, account isolation and local-only candidates on PostgreSQL')
    finally: await conn.close()
asyncio.run(run())
