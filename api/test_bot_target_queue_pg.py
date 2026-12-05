import asyncio,asyncpg,os
import bot_target_queue

async def run():
    conn=await asyncpg.connect(os.environ['DB_DSN'])
    try:
        await conn.execute('''CREATE TEMP TABLE bot_target_queries(
          id bigserial primary key,account_id bigint,query text,state text default 'pending',
          created_at timestamptz default now(),updated_at timestamptz default now(),unique(account_id,query));
          CREATE TEMP TABLE bot_target_daily(account_id bigint,utc_day date,requests integer,primary key(account_id,utc_day))''')
        await bot_target_queue.ensure_schema(conn)
        first=await bot_target_queue.enqueue(conn,1,'三国演义')
        assert first and await bot_target_queue.enqueue(conn,1,'三国演义') is None
        await conn.execute("UPDATE bot_target_queries SET state='done',updated_at=now()-interval '7 hours'")
        assert await bot_target_queue.enqueue(conn,1,'三国演义')==first
        await conn.execute('UPDATE bot_target_daily SET requests=$1',bot_target_queue.DAILY_MAX)
        assert await bot_target_queue.enqueue(conn,1,'另一个剧集') is None
        assert await conn.fetchval('SELECT count(*) FROM bot_target_queries')==1
        assert await bot_target_queue.enqueue(conn,2,'另一个剧集')
        assert (await bot_target_queue.claim(conn,1))['id']==first
        await bot_target_queue.finish(conn,1,first,False)
        assert await bot_target_queue.claim(conn,1) is None
        for attempt in (2,3):
            await conn.execute("UPDATE bot_target_queries SET retry_after=now()-interval '1 second' WHERE id=$1",first)
            assert (await bot_target_queue.claim(conn,1))['id']==first
            await bot_target_queue.finish(conn,1,first,False)
        row=await conn.fetchrow('SELECT state,attempts,retry_after FROM bot_target_queries WHERE id=$1',first)
        assert row['state']=='deferred' and row['attempts']==3 and row['retry_after'] is None
        assert await bot_target_queue.claim(conn,1) is None
        await conn.execute("UPDATE bot_target_queries SET updated_at=now()-interval '7 hours' WHERE id=$1",first)
        await conn.execute('UPDATE bot_target_daily SET requests=0 WHERE account_id=1')
        assert await bot_target_queue.enqueue(conn,1,'三国演义')==first
        assert (await bot_target_queue.claim(conn,1))['id']==first
        await bot_target_queue.recover(conn,1)
        assert await bot_target_queue.claim(conn,1) is None
        print('PASS: per-account deduplication, daily cap, bounded retry and interrupted recovery')
    finally: await conn.close()
asyncio.run(run())
