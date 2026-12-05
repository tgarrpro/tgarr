"""Recover per-message titles from retained local public evidence, without Telegram calls."""
import asyncio
import json
import random
import time
import bot_links

BATCH=500
_LOCK=825013746646
CURSOR='bot_origin_title_backfill_cursor'


def decode(raw):
    try:value=json.loads(raw or 'null')
    except (ValueError,TypeError):return (0,'',-2**63,0,0)
    if (not isinstance(value,list) or len(value)!=5 or type(value[0]) is not int or not 0<=value[0]<2**63
        or not isinstance(value[1],str) or len(value[1])>64
        or any(type(value[i]) is not int or not -(2**63)<=value[i]<2**63 for i in (2,3,4))):
        return (0,'',-2**63,0,0)
    return tuple(value)

async def run_once(conn):
    async with conn.transaction():
        if not await conn.fetchval('SELECT pg_try_advisory_xact_lock($1)',_LOCK):return 0,0,False
        raw=await conn.fetchval('SELECT value FROM config WHERE key=$1',CURSOR)
        cursor=decode(raw)
        rows=await conn.fetch('''SELECT bot_id,start_payload,chat_id,sender_id,message_id FROM bot_index_origins
          WHERE observed_title IS NULL AND (bot_id,start_payload,chat_id,sender_id,message_id)>($1,$2,$3,$4,$5)
          ORDER BY bot_id,start_payload,chat_id,sender_id,message_id LIMIT $6''',*cursor,BATCH)
        if not rows:
            await conn.execute('DELETE FROM config WHERE key=$1',CURSOR)
            await conn.execute('''INSERT INTO config(key,value) VALUES('bot_origin_title_backfill_completed','1')
              ON CONFLICT(key) DO UPDATE SET value='1',updated_at=now()''')
            await conn.execute('''INSERT INTO config(key,value)
              VALUES('bot_origin_title_backfill_due_at',extract(epoch from now()+interval '7 days')::bigint::text)
              ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''')
            return 0,0,True
        arrays=[[row[k] for row in rows] for k in ('bot_id','start_payload','chat_id','sender_id','message_id')]
        titles=await conn.fetch('''SELECT t.ord,x.title FROM unnest($1::bigint[],$2::text[],$3::bigint[],$4::bigint[],$5::bigint[])
          WITH ORDINALITY AS t(bot_id,payload,chat_id,sender_id,message_id,ord)
          JOIN LATERAL (SELECT min(v.title) AS title FROM (
            SELECT h.title FROM bot_bootstrap_hints h JOIN bot_index_bot_aliases a ON a.alias=h.alias AND a.bot_id=t.bot_id
              WHERE h.chat_id=t.chat_id AND h.sender_id=t.sender_id AND h.message_id=t.message_id AND h.start_payload=t.payload
            UNION ALL
            SELECT p.title FROM bot_index_pending_links p JOIN bot_index_bot_aliases a ON a.alias=p.alias AND a.bot_id=t.bot_id
              WHERE p.chat_id=t.chat_id AND p.sender_id=t.sender_id AND p.message_id=t.message_id AND p.start_payload=t.payload
          ) v HAVING count(DISTINCT v.title)=1) x ON true''',*arrays)
        updates=[]
        for value in titles:
            row=rows[value['ord']-1];title=value['title']
            if bot_links.safe_title(title):updates.append((row['bot_id'],row['start_payload'],row['chat_id'],row['sender_id'],row['message_id'],title.strip()))
        if updates:
            await conn.executemany('''UPDATE bot_index_origins SET observed_title=$6,central_reported_at=NULL,central_retry_after=NULL
              WHERE bot_id=$1 AND start_payload=$2 AND chat_id=$3 AND sender_id=$4 AND message_id=$5 AND observed_title IS NULL''',updates)
        last=rows[-1]
        next_cursor=[last[k] for k in ('bot_id','start_payload','chat_id','sender_id','message_id')]
        await conn.execute('''INSERT INTO config(key,value) VALUES($1,$2)
          ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',CURSOR,json.dumps(next_cursor))
    return len(rows),len(updates),False

async def worker(pool,log):
    await asyncio.sleep(random.uniform(120,240))
    while True:
        try:
            async with pool.acquire() as conn:
                raw=await conn.fetchval("SELECT value FROM config WHERE key='bot_origin_title_backfill_due_at'")
                try:due=int(raw or 0)
                except (TypeError,ValueError):due=0
                now=int(time.time())
                if now<due<=now+8*24*3600:
                    wait=min(due-now,3600)
                else:wait=0
                if wait:
                    scanned=0;done=False;busy=False
                else:
                    busy=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM downloads WHERE status IN ('pending','downloading'))
                      OR EXISTS(SELECT 1 FROM bot_media_requests WHERE state='running' OR download_state='downloading')''')
                    if not busy and await conn.fetchval("SELECT to_regclass('debrid_jobs') IS NOT NULL"):
                        busy=await conn.fetchval("SELECT EXISTS(SELECT 1 FROM debrid_jobs WHERE state='downloading')")
                    if busy:scanned=0;done=False
                    else:scanned,_,done=await run_once(conn)
            await asyncio.sleep(wait if wait else 3600 if done else 30 if busy else 5 if scanned else 300)
        except Exception as error:
            log.info('[bot-origin-titles] deferred: %s',type(error).__name__)
            await asyncio.sleep(300)
