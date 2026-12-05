"""Report verified-public-source observations as untrusted central candidates."""
import asyncio
import base64
import binascii
import gzip
import json
import random
import time
import upload_budget

BATCH = 50
MAX_BATCHES = 40  # still bounded by the shared compressed-byte budget
INTERVAL = 24 * 3600


class NotReady(Exception): pass


def acknowledgement(result, count):
    if (not isinstance(result, dict) or result.get('status') != 'ok'
            or type(result.get('count')) is not int or result['count'] != count
            or not isinstance(result.get('accepted'), str)
            or len(result['accepted']) != 4 * (((count+7)//8 + 2)//3)):
        raise ValueError('invalid resource candidate acknowledgement')
    try:
        data = base64.b64decode(result['accepted'], validate=True)
    except (ValueError, binascii.Error):
        raise ValueError('invalid resource candidate bitmap') from None
    if len(data) != (count+7)//8 or (count % 8 and data and data[-1] >> (count%8)):
        raise ValueError('invalid resource candidate bitmap length')
    return [bool(data[i//8] & (1 << (i%8))) for i in range(count)]


async def report_once(pool, post, budget_limit):
    async with pool.acquire() as conn:
        await upload_budget.ensure_schema(conn)
        uuid = await conn.fetchval("SELECT value FROM config WHERE key='instance_uuid'")
        retry = await conn.fetchval("SELECT value FROM config WHERE key='bot_resource_presence_retry_after'")
    if not uuid:
        raise NotReady()
    try: retry = int(retry or 0)
    except (ValueError, TypeError): retry = 0
    if retry > time.time() + INTERVAL: retry = 0

    async def mark(rows):
        if rows:
            async with pool.acquire() as conn:
                for r in rows:
                    async with conn.transaction():
                        live = await conn.fetchval('''SELECT 1 FROM bot_index_bots b
                            WHERE b.bot_id=$1 AND b.verified AND b.health='live' AND b.verification_scope='central' AND b.health_generation=$2
                            FOR SHARE''',r['bot_id'],r['bot_generation'])
                        if not live: continue
                        source = await conn.fetchval('''SELECT 1 FROM bot_index_public_sources
                            WHERE bot_id=$1 AND chat_id=$2 AND sender_id=$3 AND source_scope='central' AND source_generation=$4
                            FOR SHARE''',r['bot_id'],r['chat_id'],r['sender_id'],r['source_generation'])
                        if not source: continue
                        await conn.execute('''UPDATE bot_index_origins SET central_reported_at=now(),central_retry_after=NULL
                            WHERE bot_id=$1 AND start_payload=$2 AND chat_id=$3 AND sender_id=$4 AND message_id=$5''',
                            r['bot_id'],r['start_payload'],r['chat_id'],r['sender_id'],r['message_id'])

    sent = 0
    for batch_no in range(MAX_BATCHES):
        async with pool.acquire() as conn:
            rows = await conn.fetch('''
                SELECT o.bot_id,o.start_payload,o.chat_id,o.sender_id,o.message_id,r.title,
                       b.health_generation AS bot_generation,s.source_generation
                FROM bot_index_origins o
                JOIN bot_index_resources r ON r.bot_id=o.bot_id AND r.start_payload=o.start_payload
                JOIN bot_index_bots b ON b.bot_id=o.bot_id AND b.verified AND b.health='live' AND b.verification_scope='central'
                JOIN bot_index_public_sources s ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id AND s.source_scope='central'
                WHERE o.central_reported_at IS NULL AND r.health<>'dead'
                  AND (o.central_retry_after IS NULL OR o.central_retry_after<=now())
                ORDER BY o.observed_at,o.bot_id,o.message_id LIMIT $1
            ''', BATCH)
            room = await upload_budget.remaining(conn,budget_limit,lane='bot')
        if not rows:
            break
        if batch_no and batch_no % 12 == 0:
            await asyncio.sleep(60 + random.uniform(0,5))
        entries = [{'bot_id':r['bot_id'], 'start':r['start_payload'], 'chat_id':r['chat_id'],
                    'sender_id':r['sender_id'], 'message_id':r['message_id'], 'title':r['title']} for r in rows]
        payload = {'instance_uuid':uuid, 'entries':entries}
        take = upload_budget.fit_presence(payload, room)
        if not take:
            raise upload_budget.Exhausted()
        rows, entries = rows[:take], entries[:take]
        payload['entries'] = entries
        if time.time() >= retry:
            keys = [[r['bot_id'],r['start_payload'],r['chat_id'],r['sender_id'],r['message_id']] for r in rows]
            probe = {'instance_uuid':uuid,'keys':keys}
            probe_charge = len(gzip.compress(json.dumps(probe).encode(), 5))
            if probe_charge <= room // 4:
                async with pool.acquire() as conn:
                    allowed = await upload_budget.reserve(conn,probe_charge,budget_limit,lane='bot')
                if allowed:
                    try:
                        response = await post('/api/v1/bots/resource-candidates/presence', probe)
                        present = acknowledgement({'status':response.get('status'), 'count':response.get('count'),
                                                   'accepted':response.get('present')}, len(rows))
                        known = [r for r,flag in zip(rows,present) if flag]
                        await mark(known)
                        sent += len(known)
                        rows = [r for r,flag in zip(rows,present) if not flag]
                        entries = [e for e,flag in zip(entries,present) if not flag]
                        payload['entries'] = entries
                        async with pool.acquire() as conn:
                            await conn.execute("DELETE FROM config WHERE key='bot_resource_presence_retry_after'")
                    except Exception:
                        retry = int(time.time() + INTERVAL)
                        try:
                            async with pool.acquire() as conn:
                                await conn.execute('''INSERT INTO config(key,value) VALUES('bot_resource_presence_retry_after',$1)
                                  ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''', str(retry))
                        except Exception:
                            pass
        if not rows:
            continue
        charge = len(gzip.compress(json.dumps(payload).encode(), 5))
        async with pool.acquire() as conn:
            if not await upload_budget.reserve(conn,charge,budget_limit,lane='bot'):
                raise upload_budget.Exhausted()
        flags = acknowledgement(await post('/api/v1/bots/resource-candidates', payload), len(rows))
        accepted = [r for r,flag in zip(rows,flags) if flag]
        if accepted:
            await mark(accepted)
            sent += len(accepted)
        rejected = [r for r,flag in zip(rows,flags) if not flag]
        if rejected:
            async with pool.acquire() as conn:
                await conn.executemany('''UPDATE bot_index_origins SET central_retry_after=now()+interval '24 hours'
                    WHERE bot_id=$1 AND start_payload=$2 AND chat_id=$3 AND sender_id=$4 AND message_id=$5
                      AND central_reported_at IS NULL''',
                    [(r['bot_id'],r['start_payload'],r['chat_id'],r['sender_id'],r['message_id']) for r in rejected])
    return sent


async def worker(pool, post, budget_limit, log):
    await asyncio.sleep(random.uniform(180,600))
    while True:
        try:
            async with pool.acquire() as conn:
                value = await conn.fetchval("SELECT value FROM config WHERE key='bot_resources_report_checked_at'")
                retry = await conn.fetchval("SELECT value FROM config WHERE key='bot_resources_report_retry_after'")
            try: last = int(value or 0)
            except (TypeError, ValueError): last = 0
            try: retry = int(retry or 0)
            except (TypeError, ValueError): retry = 0
            now = time.time()
            if now < retry <= now + INTERVAL + upload_budget.BUDGET_JITTER:
                await asyncio.sleep(retry-now)
                continue
            if last > now + 300: last = 0
            remaining = max(0, INTERVAL-max(0,now-last)) if last else 0
            if remaining:
                await asyncio.sleep(remaining + random.uniform(0,3600))
                continue
            await report_once(pool,post,budget_limit)
            async with pool.acquire() as conn:
                await conn.execute('''INSERT INTO config(key,value) VALUES('bot_resources_report_checked_at',$1)
                    ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''', str(int(time.time())))
                await conn.execute("DELETE FROM config WHERE key='bot_resources_report_retry_after'")
            await asyncio.sleep(INTERVAL+random.uniform(0,3600))
        except upload_budget.Exhausted:
            delay=upload_budget.seconds_until_budget_window()+random.uniform(0,upload_budget.BUDGET_JITTER)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''INSERT INTO config(key,value) VALUES('bot_resources_report_retry_after', $1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time()+delay)))
            except Exception: pass
            await asyncio.sleep(delay)
        except NotReady:
            await asyncio.sleep(600)
        except Exception as e:
            log.info('[bot-resources] reporting deferred: %s', str(e)[:160])
            delay = INTERVAL + random.uniform(0,3600)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''INSERT INTO config(key,value) VALUES('bot_resources_report_retry_after',$1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''', str(int(time.time()+delay)))
            except Exception:
                pass
            await asyncio.sleep(delay)
