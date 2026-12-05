"""Contribute locally verified public bot resources with the channel protocol."""
import asyncio
import gzip
import json
import random
import time
import bot_resource_report
import upload_budget

MAX_BATCH=50
INTERVAL=24*3600


async def report_once(pool,post,limit,version,account):
    if type(account) is not int or not 0<account<2**63: return 0
    async with pool.acquire() as conn:
        uuid=await conn.fetchval("SELECT value FROM config WHERE key='instance_uuid'")
        if not uuid: return 0
        rows=await conn.fetch('''SELECT v.account_id,v.bot_id,v.start_payload,v.file_unique_id,v.file_size,v.mime_type,v.verified_at,
            r.title,o.chat_id,o.sender_id,o.message_id FROM bot_verified_media_outbox v
            JOIN bot_index_resources r ON r.bot_id=v.bot_id AND r.start_payload=v.start_payload AND r.health<>'dead'
            JOIN bot_media_requests m ON m.account_id=v.account_id AND m.bot_id=v.bot_id
              AND m.start_payload=v.start_payload AND m.state='ready' AND m.file_unique_id=v.file_unique_id
              AND m.media_verified_at>now()-interval '45 days' AND m.verified_bot_generation=v.bot_generation
              AND m.verified_source_generation=v.source_generation AND m.verified_chat_id=v.chat_id
              AND m.verified_sender_id=v.sender_id AND m.verified_message_id=v.message_id
            JOIN bot_index_bots b ON b.bot_id=v.bot_id AND b.verified AND b.health='live' AND b.health_generation=v.bot_generation
            JOIN bot_index_subscriptions sub ON sub.bot_id=v.bot_id AND sub.account_id=v.account_id
            JOIN LATERAL (SELECT o.chat_id,o.sender_id,o.message_id FROM bot_index_origins o
              JOIN bot_index_public_sources s ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id
              WHERE o.bot_id=v.bot_id AND o.start_payload=v.start_payload AND o.chat_id=v.chat_id
                AND o.sender_id=v.sender_id AND o.message_id=v.message_id AND s.source_generation=v.source_generation LIMIT 1) o ON true
            WHERE v.account_id=$2 AND v.verified_at>now()-interval '45 days'
              AND (v.retry_after IS NULL OR v.retry_after<=now())
            ORDER BY v.verified_at LIMIT $1''',MAX_BATCH,account)
        room=await upload_budget.remaining(conn,limit,lane='bot')
    if not rows: return 0
    async def forget(items):
        if items:
            async with pool.acquire() as conn:
                await conn.executemany('''DELETE FROM bot_verified_media_outbox WHERE account_id=$1 AND bot_id=$2
                    AND start_payload=$3 AND file_unique_id=$4 AND verified_at=$5''',[(r['account_id'],r['bot_id'],r['start_payload'],r['file_unique_id'],r['verified_at']) for r in items])
    known_count=0
    async with pool.acquire() as conn:
        retry=await conn.fetchval("SELECT value FROM config WHERE key='bot_media_presence_retry_after'")
    try: retry=int(retry or 0)
    except (ValueError,TypeError): retry=0
    if retry>time.time()+INTERVAL: retry=0
    if time.time()>=retry:
        keys=[[r['bot_id'],r['start_payload'],r['chat_id'],r['sender_id'],r['message_id'],r['file_unique_id']] for r in rows]
        probe={'instance_uuid':uuid,'keys':keys}
        cost=len(gzip.compress(json.dumps(probe).encode(),5))
        if cost<=room//4:
            async with pool.acquire() as conn: reserved=await upload_budget.reserve(conn,cost,limit,lane='bot')
            if reserved:
                room-=cost
                try:
                    result=await post('/api/v1/bots/media-evidence/presence',probe)
                    flags=bot_resource_report.acknowledgement({'status':result.get('status'),'count':result.get('count'),
                        'accepted':result.get('present')},len(rows))
                    known=[r for r,flag in zip(rows,flags) if flag]
                    await forget(known); known_count=len(known)
                    rows=[r for r,flag in zip(rows,flags) if not flag]
                    async with pool.acquire() as conn: await conn.execute("DELETE FROM config WHERE key='bot_media_presence_retry_after'")
                except Exception:
                    async with pool.acquire() as conn:
                        await conn.execute('''INSERT INTO config(key,value) VALUES('bot_media_presence_retry_after',$1)
                            ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time()+INTERVAL)))
    if not rows: return known_count
    def payload(items):
        return {'instance_uuid':uuid,'tgarr_version':version,'ack_format':'bitmap-v1','resources':[],
                'bot_media':[{'bot_id':r['bot_id'],'start':r['start_payload'],'title':r['title'],
                    'chat_id':r['chat_id'],'sender_id':r['sender_id'],'message_id':r['message_id'],
                    'file_unique_id':r['file_unique_id'],'file_size':r['file_size'],'mime_type':r['mime_type']} for r in items]}
    while rows:
        body=payload(rows)
        charge=len(gzip.compress(json.dumps(body).encode(),5))
        if charge<=room: break
        rows=rows[:len(rows)//2]
    if not rows: raise upload_budget.Exhausted()
    async with pool.acquire() as conn:
        if not await upload_budget.reserve(conn,charge,limit,lane='bot'): raise upload_budget.Exhausted()
    result=await post('/api/v1/contribute_resources',body)
    flags=bot_resource_report.acknowledgement({'status':result.get('status'),'count':len(rows),
        'accepted':result.get('bot_media_accepted_bitmap_v1')},len(rows))
    async with pool.acquire() as conn:
        await conn.executemany('''DELETE FROM bot_verified_media_outbox WHERE account_id=$1 AND bot_id=$2
            AND start_payload=$3 AND file_unique_id=$4 AND verified_at=$5''',[(r['account_id'],r['bot_id'],r['start_payload'],r['file_unique_id'],r['verified_at'])
            for r,ok in zip(rows,flags) if ok])
        await conn.executemany('''UPDATE bot_verified_media_outbox SET retry_after=now()+interval '24 hours'
            WHERE account_id=$1 AND bot_id=$2 AND start_payload=$3 AND file_unique_id=$4 AND verified_at=$5''',
            [(r['account_id'],r['bot_id'],r['start_payload'],r['file_unique_id'],r['verified_at']) for r,ok in zip(rows,flags) if not ok])
    return known_count+sum(flags)


async def worker(pool,post,limit,version,account,log):
    await asyncio.sleep(random.uniform(180,600))
    while True:
        try:
            async with pool.acquire() as conn:
                raw=await conn.fetchval("SELECT value FROM config WHERE key='bot_media_report_after'")
            try: after=int(raw or 0)
            except (ValueError,TypeError): after=0
            if time.time()<after<=time.time()+INTERVAL+3600:
                await asyncio.sleep(after-time.time()); continue
            for batch in range(40):
                if batch and batch%12==0: await asyncio.sleep(60+random.uniform(0,5))
                if not await report_once(pool,post,limit,version,account): break
        except Exception as e:
            log.info('[bot-media-report] deferred: %s',str(e)[:160])
        after=int(time.time()+INTERVAL+random.uniform(0,3600))
        try:
            async with pool.acquire() as conn:
                await conn.execute('''INSERT INTO config(key,value) VALUES('bot_media_report_after',$1)
                    ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(after))
        except Exception: pass
        await asyncio.sleep(INTERVAL+random.uniform(0,3600))
