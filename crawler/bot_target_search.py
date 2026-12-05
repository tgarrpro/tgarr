"""Bounded, account-local searches of already verified public bot history.

This does not message bots or treat unverified links as media. Search terms
and account identity remain local; existing public-origin reporting applies.
"""
import asyncio
import re
import bot_links
import bot_peers
import bot_target_queue

async def ensure_schema(conn):
    await bot_target_queue.ensure_schema(conn)


async def enqueue_authorized_direct(conn,account,query):
    """Queue only supported bots with explicit consent; eligibility is rechecked."""
    import bot_direct_jobs
    bots=await conn.fetch('''SELECT p.bot_id FROM bot_direct_permissions p
        JOIN bot_index_bots b ON b.bot_id=p.bot_id AND b.verified AND b.health='live'
        JOIN bot_index_subscriptions s ON s.account_id=p.account_id AND s.bot_id=p.bot_id
        JOIN bot_media_requests r ON r.account_id=p.account_id AND r.bot_id=p.bot_id
            AND r.state='ready' AND r.file_unique_id IS NOT NULL
            AND r.media_verified_at>now()-interval '45 days' AND r.verified_bot_generation=b.health_generation
        WHERE p.account_id=$1 AND p.enabled AND p.adapter='sotv-v1'
          AND length(regexp_replace(lower($2),'[^[:alnum:]]','','g'))>=2
          AND strpos(regexp_replace(lower(coalesce(r.source_title,'') || ' ' || coalesce(r.file_name,'')),
              '[^[:alnum:]]','','g'),regexp_replace(lower($2),'[^[:alnum:]]','','g'))>0
          AND EXISTS(SELECT 1 FROM bot_index_bot_aliases a WHERE a.bot_id=p.bot_id AND a.alias='sotv')
          AND EXISTS(SELECT 1 FROM bot_index_public_sources o WHERE o.bot_id=p.bot_id)
        GROUP BY p.bot_id ORDER BY count(*) DESC,max(r.media_verified_at) DESC,p.bot_id LIMIT 2''',account,query)
    for row in bots:
        await bot_direct_jobs.enqueue(conn,account,row['bot_id'],query)


valid_query=bot_target_queue.valid_query
enqueue=bot_target_queue.enqueue


async def query_page(client,limited_call,chat_peer,sender_peer,query,before_id=0):
    from pyrogram import raw,utils
    req=raw.functions.messages.Search(peer=chat_peer,from_id=sender_peer,q=query,
        filter=raw.types.InputMessagesFilterEmpty(),min_date=0,max_date=0,offset_id=before_id,
        add_offset=0,limit=50,min_id=0,max_id=0,hash=0)
    result=await limited_call('search_messages',lambda:client.invoke(req,sleep_threshold=0),wait=False,user=True)
    return await utils.parse_messages(client,result,replies=0)


async def search_once(pool,client,limited_call,account,query,fetch=query_page,resolve=bot_peers.resolve_source):
    if type(account) is not int or not 0<account<2**63 or not valid_query(query):
        raise ValueError('invalid local query')
    async with pool.acquire() as conn:
        sources=await conn.fetch('''SELECT picked.* FROM (
            SELECT DISTINCT ON (s.bot_id) s.bot_id,s.chat_id,s.sender_id,s.chat_username,s.sender_username,
                stats.successes,stats.latest FROM bot_index_public_sources s
            JOIN bot_index_bots b ON b.bot_id=s.bot_id AND b.verified AND b.health='live'
            JOIN bot_index_subscriptions sub ON sub.bot_id=s.bot_id AND sub.account_id=$1
            JOIN LATERAL (SELECT count(*) AS successes,max(r.media_verified_at) AS latest,
                    count(*) FILTER(WHERE r.verified_chat_id=s.chat_id AND r.verified_sender_id=s.sender_id) AS source_successes
                FROM bot_media_requests r WHERE r.account_id=$1 AND r.bot_id=s.bot_id
                  AND length(regexp_replace(lower($2),'[^[:alnum:]]','','g'))>=2
                  AND r.state='ready' AND r.file_unique_id IS NOT NULL
                  AND r.media_verified_at>now()-interval '45 days'
                  AND strpos(regexp_replace(lower(coalesce(r.source_title,'') || ' ' || coalesce(r.file_name,'')),
                    '[^[:alnum:]]','','g'),regexp_replace(lower($2),'[^[:alnum:]]','','g'))>0
                  AND r.verified_bot_generation=b.health_generation) stats ON stats.successes>0
            ORDER BY s.bot_id,stats.source_successes DESC,s.chat_id,s.sender_id) picked
            ORDER BY picked.successes DESC,picked.latest DESC,picked.bot_id LIMIT 2''',account,query)
    added=0
    for source in sources:
        bot,chat,sender=source['bot_id'],source['chat_id'],source['sender_id']
        async with pool.acquire() as conn:
            aliases={r['alias']:bot for r in await conn.fetch(
                'SELECT alias FROM bot_index_bot_aliases WHERE bot_id=$1',bot)}
        if not aliases: continue
        peer,sender_peer=await asyncio.wait_for(resolve(client,limited_call,chat,source['chat_username'],
                                                       sender,source['sender_username']),30)
        messages=[]; before=0
        for _ in range(2):
            page=await asyncio.wait_for(fetch(client,limited_call,peer,sender_peer,query.strip(),before),30)
            messages.extend(page[:50])
            ids=[getattr(msg,'id',None) for msg in page if type(getattr(msg,'id',None)) is int and msg.id>0]
            if len(page)<50 or not ids: break
            next_before=min(ids)
            if before and next_before>=before: break
            before=next_before
        for msg in messages[:100]:
            mid=getattr(msg,'id',None)
            if (type(mid) is not int or not 0<mid<2**31 or getattr(getattr(msg,'chat',None),'id',None)!=chat
                    or getattr(getattr(msg,'from_user',None),'id',None)!=sender):
                continue
            entries=bot_links.extract_message(msg,aliases)
            async with pool.acquire() as conn, conn.transaction():
                eligible=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM bot_index_public_sources s
                    JOIN bot_index_bots b ON b.bot_id=s.bot_id AND b.verified AND b.health='live'
                    JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id AND sub.account_id=$1
                    WHERE s.bot_id=$2 AND s.chat_id=$3 AND s.sender_id=$4)''',account,bot,chat,sender)
                if not eligible: continue
                for entry in entries:
                    if entry['bot_id']!=bot or not bot_links.safe_title(entry['title']): continue
                    await conn.execute('''INSERT INTO bot_index_resources(bot_id,start_payload,title) VALUES($1,$2,$3)
                        ON CONFLICT(bot_id,start_payload) DO NOTHING''',bot,entry['start'],entry['title'])
                    await conn.execute('''INSERT INTO bot_index_origins(bot_id,start_payload,chat_id,sender_id,message_id,posted_at,observed_title)
                        VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT(bot_id,start_payload,chat_id,sender_id,message_id)
                        DO UPDATE SET posted_at=COALESCE(bot_index_origins.posted_at,EXCLUDED.posted_at),
                          central_reported_at=CASE WHEN bot_index_origins.observed_title IS DISTINCT FROM EXCLUDED.observed_title THEN NULL ELSE bot_index_origins.central_reported_at END,
                          central_retry_after=CASE WHEN bot_index_origins.observed_title IS DISTINCT FROM EXCLUDED.observed_title THEN NULL ELSE bot_index_origins.central_retry_after END,
                          observed_title=EXCLUDED.observed_title''',
                        bot,entry['start'],chat,sender,mid,getattr(msg,'date',None),entry['title'])
                    added+=1
    return added


async def worker(pool,client,limited_call,account,log):
    async with pool.acquire() as conn:
        await bot_target_queue.recover(conn,account)
    while True:
        try:
            async with pool.acquire() as conn:
                row=await bot_target_queue.claim(conn,account)
            if not row:
                await asyncio.sleep(5); continue
            try:
                await search_once(pool,client,limited_call,account,row['query'])
                async with pool.acquire() as conn:
                    await enqueue_authorized_direct(conn,account,row['query'])
                success=True
            except Exception as error:
                log.info('[bot-target-search] deferred: %s',type(error).__name__)
                success=False
            async with pool.acquire() as conn:
                await bot_target_queue.finish(conn,account,row['id'],success)
        except Exception as error:
            log.info('[bot-target-search] deferred: %s',type(error).__name__)
            await asyncio.sleep(30)
