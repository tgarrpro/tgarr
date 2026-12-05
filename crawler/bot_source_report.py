"""Share public source evidence for unverified bot aliases, within budget."""
import asyncio
import gzip
import json
import random
import time
import upload_budget
from bot_resource_report import acknowledgement, NotReady

BATCH=50
MAX_BATCHES=40  # still bounded by the shared compressed-byte budget
INTERVAL=24*3600


async def report_once(pool,post,limit):
    async with pool.acquire() as conn:
        await upload_budget.ensure_schema(conn)
        uuid=await conn.fetchval("SELECT value FROM config WHERE key='instance_uuid'")
        retry=await conn.fetchval("SELECT value FROM config WHERE key='bot_source_presence_retry_after'")
    if not uuid: raise NotReady()
    try: retry=int(retry or 0)
    except (ValueError,TypeError): retry=0
    if retry>time.time()+INTERVAL: retry=0

    async def mark(rows):
        if not rows: return
        async with pool.acquire() as conn:
            for r in rows:
                async with conn.transaction():
                    bot=await conn.fetchval('''SELECT 1 FROM bot_index_bots WHERE bot_id=$1 AND verified
                        AND health='live' AND verification_scope='central' AND health_generation=$2 FOR SHARE''',r['source_bot_id'],r['bot_generation'])
                    if not bot: continue
                    source=await conn.fetchval('''SELECT 1 FROM bot_index_public_sources WHERE bot_id=$1
                        AND chat_id=$2 AND sender_id=$3 AND source_scope='central' AND source_generation=$4 FOR SHARE''',
                        r['source_bot_id'],r['chat_id'],r['sender_id'],r['source_generation'])
                    if not source: continue
                    keys=(r['alias'],r['start_payload'],r['chat_id'],r['sender_id'],r['message_id'])
                    await conn.execute('''UPDATE bot_index_pending_links SET central_reported_at=now(),central_retry_after=NULL
                        WHERE alias=$1 AND start_payload=$2 AND chat_id=$3 AND sender_id=$4 AND message_id=$5''',*keys)
                    await conn.execute('''DELETE FROM bot_index_pending_links WHERE alias=$1 AND start_payload=$2
                        AND chat_id=$3 AND sender_id=$4 AND message_id=$5 AND promoted_at IS NOT NULL''',*keys)

    total=0
    for batch_no in range(MAX_BATCHES):
        async with pool.acquire() as conn:
            rows=await conn.fetch('''
                SELECT p.alias,p.start_payload,p.chat_id,p.sender_id,p.message_id,p.title,owner.bot_id AS source_bot_id,
                       owner.bot_generation,owner.source_generation
                FROM bot_index_pending_links p
                JOIN LATERAL (SELECT s.bot_id,b.health_generation AS bot_generation,s.source_generation FROM bot_index_public_sources s
                    JOIN bot_index_bots b ON b.bot_id=s.bot_id AND b.verified AND b.health='live' AND b.verification_scope='central'
                    WHERE s.chat_id=p.chat_id AND s.sender_id=p.sender_id AND s.source_scope='central' ORDER BY s.bot_id LIMIT 1) owner ON true
                LEFT JOIN bot_candidate_queue q ON q.alias=p.alias
                WHERE p.central_reported_at IS NULL
                  AND (p.central_retry_after IS NULL OR p.central_retry_after<=now())
                ORDER BY (q.state='reported') DESC NULLS LAST,p.observed_at,p.alias,p.message_id LIMIT $1
            ''',BATCH)
            room=await upload_budget.remaining(conn,limit,lane='bot')
        if not rows: break
        if batch_no and batch_no%12==0: await asyncio.sleep(60+random.uniform(0,5))
        entries=[{'alias':r['alias'],'start':r['start_payload'],'source_bot_id':r['source_bot_id'],
                  'chat_id':r['chat_id'],'sender_id':r['sender_id'],'message_id':r['message_id'],'title':r['title']} for r in rows]
        payload={'instance_uuid':uuid,'entries':entries}
        take=upload_budget.fit_presence(payload,room)
        if not take: raise upload_budget.Exhausted()
        rows,entries=rows[:take],entries[:take]
        payload['entries']=entries
        if time.time()>=retry:
            keys=[[r['alias'],r['start_payload'],r['source_bot_id'],r['chat_id'],r['sender_id'],r['message_id']] for r in rows]
            probe={'instance_uuid':uuid,'keys':keys}
            charge=len(gzip.compress(json.dumps(probe).encode(),5))
            if charge<=room//4:
                async with pool.acquire() as conn:
                    allowed=await upload_budget.reserve(conn,charge,limit,lane='bot')
                if allowed:
                    try:
                        response=await post('/api/v1/bots/source-candidates/presence',probe)
                        flags=acknowledgement({'status':response.get('status'),'count':response.get('count'),
                                               'accepted':response.get('present')},len(rows))
                        known=[r for r,flag in zip(rows,flags) if flag]
                        await mark(known); total+=len(known)
                        rows=[r for r,flag in zip(rows,flags) if not flag]
                        entries=[e for e,flag in zip(entries,flags) if not flag]
                        payload['entries']=entries
                        async with pool.acquire() as conn:
                            await conn.execute("DELETE FROM config WHERE key='bot_source_presence_retry_after'")
                    except Exception:
                        retry=int(time.time()+INTERVAL)
                        try:
                            async with pool.acquire() as conn:
                                await conn.execute('''INSERT INTO config(key,value) VALUES('bot_source_presence_retry_after',$1)
                                  ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(retry))
                        except Exception: pass
        if not rows: continue
        charge=len(gzip.compress(json.dumps(payload).encode(),5))
        async with pool.acquire() as conn:
            if not await upload_budget.reserve(conn,charge,limit,lane='bot'): raise upload_budget.Exhausted()
        flags=acknowledgement(await post('/api/v1/bots/source-candidates',payload),len(rows))
        accepted=[r for r,flag in zip(rows,flags) if flag]
        await mark(accepted); total+=len(accepted)
        rejected=[r for r,flag in zip(rows,flags) if not flag]
        if rejected:
            async with pool.acquire() as conn:
                await conn.executemany('''UPDATE bot_index_pending_links SET central_retry_after=now()+interval '24 hours'
                    WHERE alias=$1 AND start_payload=$2 AND chat_id=$3 AND sender_id=$4 AND message_id=$5
                      AND central_reported_at IS NULL''',
                    [(r['alias'],r['start_payload'],r['chat_id'],r['sender_id'],r['message_id']) for r in rejected])
    return total


async def worker(pool,post,limit,log):
    await asyncio.sleep(random.uniform(180,600))
    while True:
        try:
            async with pool.acquire() as conn:
                last=await conn.fetchval("SELECT value FROM config WHERE key='bot_source_report_checked_at'")
                retry=await conn.fetchval("SELECT value FROM config WHERE key='bot_source_report_retry_after'")
            try: last=int(last or 0)
            except (ValueError,TypeError): last=0
            try: retry=int(retry or 0)
            except (ValueError,TypeError): retry=0
            now=time.time()
            if now<retry<=now+INTERVAL+upload_budget.BUDGET_JITTER:
                await asyncio.sleep(retry-now); continue
            if last>now+300: last=0
            if last and now-last<INTERVAL:
                await asyncio.sleep(INTERVAL-max(0,now-last)+random.uniform(0,3600)); continue
            await report_once(pool,post,limit)
            async with pool.acquire() as conn:
                await conn.execute('''INSERT INTO config(key,value) VALUES('bot_source_report_checked_at',$1)
                    ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time())))
                await conn.execute("DELETE FROM config WHERE key='bot_source_report_retry_after'")
            await asyncio.sleep(INTERVAL+random.uniform(0,3600))
        except upload_budget.Exhausted:
            delay=upload_budget.seconds_until_budget_window()+random.uniform(0,upload_budget.BUDGET_JITTER)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''INSERT INTO config(key,value) VALUES('bot_source_report_retry_after', $1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time()+delay)))
            except Exception: pass
            await asyncio.sleep(delay)
        except NotReady:
            await asyncio.sleep(600)
        except Exception as e:
            log.info('[bot-source] reporting deferred: %s',str(e)[:160])
            delay=INTERVAL+random.uniform(0,3600)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''INSERT INTO config(key,value) VALUES('bot_source_report_retry_after',$1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time()+delay)))
            except Exception: pass
            await asyncio.sleep(delay)
