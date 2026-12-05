import asyncio,asyncpg,os
import bot_direct_jobs as jobs

async def run():
    conn=await asyncpg.connect(os.environ['DB_DSN'])
    try:
        # Exercise real-schema migration before creating temp fixtures. A
        # permanent table cannot reference a temporary fixture table.
        await jobs.ensure_schema(conn)
        await jobs.ensure_schema(conn)
        await conn.execute('''CREATE TEMP TABLE bot_direct_permissions(account_id bigint,bot_id bigint,enabled boolean,adapter text);
          CREATE TEMP TABLE bot_index_bots(bot_id bigint,verified boolean,health text,health_generation bigint);
          CREATE TEMP TABLE bot_index_subscriptions(account_id bigint,bot_id bigint);
          CREATE TEMP TABLE bot_index_bot_aliases(bot_id bigint,alias text);
          CREATE TEMP TABLE bot_index_public_sources(bot_id bigint);
          CREATE TEMP TABLE bot_media_requests(account_id bigint,bot_id bigint,state text,file_unique_id text,
            media_verified_at timestamptz,verified_bot_generation bigint,source_title text,file_name text);
          CREATE TEMP TABLE bot_direct_candidates(account_id bigint,bot_id bigint,start_payload text,title text,
            bot_message_id bigint,observed_at timestamptz default now(),primary key(account_id,bot_id,start_payload));
          CREATE TEMP TABLE bot_direct_search_jobs(id bigserial primary key,account_id bigint,bot_id bigint,query text,
            state text default 'pending',request_message_id bigint,cursor_message_id bigint,cursor_digest text,
            pages integer default 0,callback_inflight boolean default false,retry_after timestamptz,
            cursor_page integer,cursor_page_total integer,
            created_at timestamptz default now(),updated_at timestamptz default now());
          CREATE UNIQUE INDEX ON bot_direct_search_jobs(account_id,bot_id,query)
            WHERE state IN ('pending','running','sending','partial','ambiguous');
          CREATE TEMP TABLE bot_direct_seen_pages(job_id bigint,digest text,primary key(job_id,digest));
          CREATE TEMP TABLE bot_media_bot_backoff(account_id bigint,bot_id bigint,retry_after timestamptz);
          INSERT INTO bot_index_bots VALUES(7,true,'live',1);
          INSERT INTO bot_index_subscriptions VALUES(1,7);
          INSERT INTO bot_index_bot_aliases VALUES(7,'sotv');
          INSERT INTO bot_index_public_sources VALUES(7);
          INSERT INTO bot_media_requests VALUES(1,7,'ready','uid',now(),1,'三国演义 另一个剧集 第三个剧集','file')''')
        assert await jobs.enqueue(conn,1,7,'三国演义') is None
        await conn.execute("INSERT INTO bot_direct_permissions VALUES(1,7,true,'sotv-v1')")
        assert await jobs.enqueue(conn,1,7,'完全不相关') is None
        first=await jobs.enqueue(conn,1,7,'三国演义'); assert first
        await conn.execute("INSERT INTO bot_media_bot_backoff VALUES(1,7,now()+interval '1 hour')")
        assert await jobs.claim(conn,1) is None
        await conn.execute("DELETE FROM bot_media_bot_backoff")
        assert (await jobs.claim(conn,1))['id']==first
        assert await jobs.defer_unsent(conn,1,first,300) and await jobs.claim(conn,1) is None
        await conn.execute("UPDATE bot_direct_search_jobs SET retry_after=now()-interval '1 second' WHERE id=$1",first)
        assert (await jobs.claim(conn,1))['id']==first
        assert await jobs.begin_send(conn,1,first)
        assert await jobs.defer_before_send(conn,1,first,300)
        assert await jobs.claim(conn,1) is None
        await conn.execute("UPDATE bot_direct_search_jobs SET retry_after=now()-interval '1 second' WHERE id=$1",first)
        assert (await jobs.claim(conn,1))['id']==first and await jobs.begin_send(conn,1,first)
        await jobs.recover_interrupted(conn,1)
        assert await conn.fetchval('SELECT state FROM bot_direct_search_jobs WHERE id=$1',first)=='ambiguous'
        assert await jobs.enqueue(conn,1,7,'三国演义') is None
        second=await jobs.enqueue(conn,1,7,'另一个剧集'); assert (await jobs.claim(conn,1))['id']==second
        assert await jobs.begin_send(conn,1,second) and await jobs.sent(conn,1,second,100)
        p1={'message_id':101,'digest':'a'*64,'links':[{'bot_id':7,'title':'另一个剧集 第1集','start':'one'}]}
        p2={'message_id':101,'digest':'b'*64,'links':[{'bot_id':7,'title':'另一个剧集 第2集','start':'two'}]}
        assert await jobs.save_page(conn,1,second,p1)
        assert not await jobs.save_page(conn,1,second,p2)
        assert await jobs.before_callback(conn,1,second,101,'a'*64)
        assert not await jobs.before_callback(conn,1,second,101,'a'*64)
        assert await jobs.cancel_before_callback(conn,1,second,101,'a'*64)
        assert await jobs.before_callback(conn,1,second,101,'a'*64)
        assert await jobs.save_page(conn,1,second,p2)
        assert await jobs.finish(conn,1,second,complete=True)=='complete'
        assert await jobs.enqueue(conn,1,7,'另一个剧集') is None
        await conn.execute("UPDATE bot_direct_search_jobs SET updated_at=now()-interval '25 hours' WHERE id=$1",second)
        later=await jobs.enqueue(conn,1,7,'另一个剧集'); assert later and later!=second
        await conn.execute("UPDATE bot_direct_search_jobs SET state='complete' WHERE id=$1",later)
        assert await conn.fetchval('SELECT count(*) FROM bot_direct_candidates WHERE account_id=1')==2
        third=await jobs.enqueue(conn,1,7,'第三个剧集'); assert (await jobs.claim(conn,1))['id']==third
        assert await jobs.begin_send(conn,1,third) and await jobs.sent(conn,1,third,200)
        p3={'message_id':201,'digest':'c'*64,'links':[{'bot_id':7,'title':'第三个剧集 第1集','start':'three'}]}
        assert await jobs.save_page(conn,1,third,p3) and await jobs.before_callback(conn,1,third,201,'c'*64)
        await jobs.recover_interrupted(conn,1)
        assert await conn.fetchval('SELECT state FROM bot_direct_search_jobs WHERE id=$1',third)=='ambiguous'
        assert await jobs.claim(conn,2) is None
        await conn.execute("UPDATE bot_direct_search_jobs SET updated_at=now()-interval '25 hours' WHERE id=$1",first)
        retry=await jobs.enqueue(conn,1,7,'三国演义')
        assert retry and retry!=first
        assert await conn.fetchval('SELECT state FROM bot_direct_search_jobs WHERE id=$1',first)=='superseded'
        assert await jobs.enqueue(conn,1,7,'三国演义') is None
        await conn.execute("UPDATE bot_direct_search_jobs SET state='complete' WHERE id=$1",retry)
        await conn.execute("INSERT INTO bot_media_requests VALUES(1,7,'ready','uid2',now(),1,'Example Show','file')")
        fourth=await jobs.enqueue(conn,1,7,'Example Show');assert fourth
        assert (await jobs.claim(conn,1))['id']==fourth
        assert await jobs.begin_send(conn,1,fourth) and await jobs.sent(conn,1,fourth,300)
        numbered1={'message_id':301,'digest':'d'*64,'page_number':1,'page_total':3,
          'links':[{'bot_id':7,'title':'Example Show S01E01','start':'four'}]}
        numbered2={'message_id':301,'digest':'e'*64,'page_number':2,'page_total':3,
          'links':[{'bot_id':7,'title':'Example Show S01E02','start':'five'}]}
        assert await jobs.save_page(conn,1,fourth,numbered1)
        assert await jobs.before_callback(conn,1,fourth,301,'d'*64)
        assert await jobs.finish(conn,1,fourth)=='ambiguous'
        await conn.execute("INSERT INTO bot_media_bot_backoff VALUES(1,7,now()+interval '1 hour')")
        assert await jobs.claim_reconcile(conn,1) is None
        await conn.execute("DELETE FROM bot_media_bot_backoff")
        claim=await jobs.claim_reconcile(conn,1);assert claim and claim['id']==fourth
        await jobs.recover_interrupted(conn,1)
        assert await jobs.claim_reconcile(conn,1) is None
        await conn.execute("UPDATE bot_direct_search_jobs SET retry_after=now()-interval '1 second' WHERE id=$1",fourth)
        claim=await jobs.claim_reconcile(conn,1);assert claim and claim['id']==fourth
        assert not await jobs.save_reconciled_page(conn,1,fourth,{**numbered2,'page_number':3})
        assert not await jobs.save_reconciled_page(conn,1,fourth,{**numbered2,'message_id':300})
        assert not await jobs.save_reconciled_page(conn,1,fourth,{**numbered2,'page_total':4})
        assert await jobs.save_reconciled_page(conn,1,fourth,{**numbered2,'message_id':302})
        assert await jobs.finish(conn,1,fourth,retry_seconds=60)=='partial'
        result=await conn.fetchrow('SELECT cursor_page,cursor_page_total,callback_inflight FROM bot_direct_search_jobs WHERE id=$1',fourth)
        assert result['cursor_page']==2 and result['cursor_page_total']==3 and not result['callback_inflight']
        print('PASS: direct-bot local pages, consent, account fencing and ambiguous crash safety')
    finally: await conn.close()
asyncio.run(run())
