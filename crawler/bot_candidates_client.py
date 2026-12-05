"""Batch public bot-name candidates without exposing message or session data."""
import asyncio
import gzip
import json
import random
import time
import upload_budget

BATCH = 50
MAX_BATCHES = 5
INTERVAL = 24 * 3600
RETRY = 6 * 3600


async def report_once(pool, post, budget_limit):
    """Send bounded batches and acknowledge only names accepted by centre."""
    async with pool.acquire() as conn:
        await upload_budget.ensure_schema(conn)
        # A reported alias can be rediscovered after expiry; the centre also
        # deduplicates it. Pending work is never deleted by this maintenance.
        await conn.execute("DELETE FROM bot_candidate_queue WHERE state='reported' AND reported_at < now()-interval '90 days'")
    total = 0
    for _ in range(MAX_BATCHES):
        async with pool.acquire() as conn:
            rows = await conn.fetch("SELECT alias FROM bot_candidate_queue WHERE state='pending' ORDER BY discovered_at,alias LIMIT $1", BATCH)
        names = [r['alias'] for r in rows]
        if not names:
            break
        payload = {'names': names}
        # _central_post uses exactly these JSON and gzip settings.
        charge = len(gzip.compress(json.dumps(payload).encode(), 5))
        async with pool.acquire() as conn:
            if not await upload_budget.reserve(conn,charge,budget_limit,lane='bot'):
                raise upload_budget.Exhausted()
        result = await post('/api/v1/bots/candidates', payload)
        accepted = result.get('accepted') if isinstance(result, dict) and result.get('status') == 'ok' else None
        if (not isinstance(accepted, list) or any(not isinstance(x, str) for x in accepted)
                or len(set(accepted)) != len(accepted) or not set(accepted).issubset(names)):
            raise ValueError('invalid candidate acknowledgement')
        if not accepted:
            break
        async with pool.acquire() as conn:
            await conn.execute("UPDATE bot_candidate_queue SET state='reported',reported_at=now() WHERE state='pending' AND alias=ANY($1::text[])", accepted)
        total += len(accepted)
        if len(accepted) < len(names):
            break
    return total


async def worker(pool, post, budget_limit, log):
    await asyncio.sleep(random.uniform(180, 600))
    while True:
        try:
            async with pool.acquire() as conn:
                value = await conn.fetchval("SELECT value FROM config WHERE key='bot_candidates_checked_at'")
                retry = await conn.fetchval("SELECT value FROM config WHERE key='bot_candidates_retry_after'")
            try: last = int(value or 0)
            except (ValueError, TypeError): last = 0
            try: retry = int(retry or 0)
            except (ValueError, TypeError): retry = 0
            now = time.time()
            if now < retry <= now + INTERVAL + upload_budget.BUDGET_JITTER:
                await asyncio.sleep(retry - now)
                continue
            if last > now + 300: last = 0
            remaining = max(0, INTERVAL - max(0, now - last)) if last else 0
            if remaining:
                await asyncio.sleep(remaining + random.uniform(0, 3600))
                continue
            await report_once(pool, post, budget_limit)
            async with pool.acquire() as conn:
                await conn.execute('''INSERT INTO config(key,value) VALUES('bot_candidates_checked_at',$1)
                    ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''', str(int(time.time())))
                await conn.execute("DELETE FROM config WHERE key='bot_candidates_retry_after'")
            await asyncio.sleep(INTERVAL + random.uniform(0, 3600))
        except upload_budget.Exhausted:
            delay=upload_budget.seconds_until_budget_window()+random.uniform(0,upload_budget.BUDGET_JITTER)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''INSERT INTO config(key,value) VALUES('bot_candidates_retry_after',$1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time()+delay)))
            except Exception: pass
            await asyncio.sleep(delay)
        except Exception as e:
            log.info('[bot-candidates] reporting deferred: %s', str(e)[:160])
            delay = RETRY + random.uniform(0, 3600)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''INSERT INTO config(key,value) VALUES('bot_candidates_retry_after',$1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''', str(int(time.time() + delay)))
            except Exception:
                pass
            await asyncio.sleep(delay)
