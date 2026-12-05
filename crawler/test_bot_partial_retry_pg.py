import asyncio
import os
import uuid
from datetime import datetime,timezone
from types import SimpleNamespace

import asyncpg
import bot_index
import bot_scan_source


class Acquire:
    def __init__(self,conn):self.conn=conn
    async def __aenter__(self):return self.conn
    async def __aexit__(self,*args):pass


class Pool:
    def __init__(self,conn):self.conn=conn
    def acquire(self):return Acquire(self.conn)


async def main():
    conn=await asyncpg.connect(os.environ['DB_DSN'])
    schema='partial_test_'+uuid.uuid4().hex
    await conn.execute('CREATE SCHEMA "'+schema+'"')
    try:
        await conn.execute('SET search_path TO "'+schema+'"')
        await bot_index.ensure_schema(conn)
        await conn.execute('''INSERT INTO bot_index_bots(bot_id,username,title,verified,health)
            VALUES(7,'testbot','Test bot',true,'live');
          INSERT INTO bot_index_bot_aliases(alias,bot_id) VALUES('testbot',7);
          INSERT INTO bot_index_subscriptions(account_id,bot_id) VALUES(1,7);
          INSERT INTO bot_account_dialogs(account_id,bot_id,username,title) VALUES(1,7,'testbot','Test bot');
          INSERT INTO bot_index_public_sources(bot_id,chat_id,chat_username,sender_id,sender_username)
            VALUES(7,-100,'publicgroup',8,'senderbot');
          INSERT INTO bot_index_jobs(account_id,chat_id,sender_id,upper_id,before_id,seen,status,initial_count,updated_at)
            VALUES(1,-100,8,200,100,10,'partial',100,now()-interval '2 hours')''')
        calls=[]
        async def resolve(*args):return object(),object()
        async def empty(*args,**kwargs):calls.append('fetch');return [],100
        pool=Pool(conn)
        async def run(fetch=empty):
            return await bot_scan_source.scan_one(pool,None,None,1,7,-100,8,resolve=resolve,fetch=fetch)
        assert await run()=='partial'
        row=await conn.fetchrow('''SELECT before_id,partial_retries,extract(epoch from partial_retry_after-now()) AS delay
          FROM bot_index_jobs''')
        assert row['before_id']==100 and row['partial_retries']==1 and 7100<row['delay']<=7200
        assert await run()=='partial' and len(calls)==1
        await conn.execute("UPDATE bot_index_jobs SET partial_retry_after=now()-interval '1 second'")
        assert await run()=='partial'
        row=await conn.fetchrow('''SELECT partial_retries,extract(epoch from partial_retry_after-now()) AS delay FROM bot_index_jobs''')
        assert row['partial_retries']==2 and 14300<row['delay']<=14400
        await conn.execute("UPDATE bot_index_jobs SET partial_retry_after=now()-interval '1 second'")
        message=SimpleNamespace(id=99,chat=SimpleNamespace(id=-100),from_user=SimpleNamespace(id=8),
                                date=datetime.now(timezone.utc),text='',entities=[])
        async def progress(*args,**kwargs):calls.append('progress');return [message],100
        assert await run(progress)=='running'
        row=await conn.fetchrow('SELECT before_id,partial_retries,partial_retry_after FROM bot_index_jobs')
        assert row['before_id']==99 and row['partial_retries']==0 and row['partial_retry_after'] is None
        await conn.execute('''UPDATE bot_index_jobs SET status='partial',seen=9998,before_id=100,window_seen=9998,
          boundary_second=1700000000,window_max_date=0,initial_count=55800,partial_retry_after=now()+interval '2 hours',updated_at=now()''')
        assert await run()=='partial' and calls==['fetch','fetch','progress']  # new window waits at least five minutes
        await conn.execute("UPDATE bot_index_jobs SET updated_at=now()-interval '6 minutes'")
        gap_message=SimpleNamespace(id=99,chat=SimpleNamespace(id=-100),from_user=SimpleNamespace(id=8),
                                    date=datetime.fromtimestamp(1699999990,timezone.utc),text='',entities=[])
        async def gap_progress(*args,**kwargs):
            calls.append('gap')
            assert kwargs['max_date']==1700000001
            return [gap_message],55800
        assert await run(gap_progress)=='running'
        row=await conn.fetchrow('SELECT before_id,window_max_date,window_seen FROM bot_index_jobs')
        assert row['before_id']==99 and row['window_max_date']==1700000001 and row['window_seen']==1
        await conn.execute('DELETE FROM bot_account_dialogs WHERE account_id=1 AND bot_id=7')
        assert await run()=='unavailable' and calls==['fetch','fetch','progress','gap']
        await conn.execute('DELETE FROM bot_index_subscriptions WHERE account_id=1 AND bot_id=7')
        assert await run()=='unavailable' and calls==['fetch','fetch','progress','gap']
        print('PASS: partial public-source pagination retries with persisted exponential backoff, preserving checkpoint and subscription')
    finally:
        await conn.execute('SET search_path TO public')
        await conn.execute('DROP SCHEMA "'+schema+'" CASCADE')
        await conn.close()


asyncio.run(main())
