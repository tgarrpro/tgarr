"""Budgeted upload of untrusted public source hints."""
import asyncio
import gzip
import json
import random
import time
import upload_budget
import bot_index
from bot_resource_report import acknowledgement, NotReady

BATCH=50
MAX_BATCHES=10
INTERVAL=24*3600


async def report_once(pool,post,limit):
    async with pool.acquire() as conn:
        uuid=await conn.fetchval("SELECT value FROM config WHERE key='instance_uuid'")
        if not uuid: raise NotReady()
        await conn.execute("DELETE FROM bot_bootstrap_hints WHERE central_reported_at<now()-interval '90 days'")
        missing=await conn.fetch('''SELECT DISTINCT h.alias FROM bot_bootstrap_hints h
            WHERE h.central_reported_at IS NULL AND NOT EXISTS(SELECT 1 FROM bot_candidate_queue q WHERE q.alias=h.alias)
            ORDER BY h.alias LIMIT 50''')
        if missing: await bot_index.discover_names(conn,[r['alias'] for r in missing],include_verified=True)
    # Resource hints remain local; bot aliases are sent separately.
    return 0


async def worker(pool,post,limit,log):
    await asyncio.sleep(random.uniform(180,600))
    while True:
        try:
            async with pool.acquire() as conn:
                last=await conn.fetchval("SELECT value FROM config WHERE key='bot_bootstrap_report_checked_at'")
                retry=await conn.fetchval("SELECT value FROM config WHERE key='bot_bootstrap_report_retry_after'")
            try: last=int(last or 0)
            except (TypeError,ValueError): last=0
            try: retry=int(retry or 0)
            except (TypeError,ValueError): retry=0
            now=time.time()
            if now<retry<=now+INTERVAL+upload_budget.BUDGET_JITTER:
                await asyncio.sleep(retry-now); continue
            if last>now+300: last=0
            if last and now-last<INTERVAL:
                await asyncio.sleep(INTERVAL-max(0,now-last)+random.uniform(0,3600)); continue
            await report_once(pool,post,limit)
            async with pool.acquire() as conn:
                await conn.execute('''INSERT INTO config(key,value) VALUES('bot_bootstrap_report_checked_at',$1)
                    ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time())))
                await conn.execute("DELETE FROM config WHERE key='bot_bootstrap_report_retry_after'")
            await asyncio.sleep(INTERVAL+random.uniform(0,3600))
        except upload_budget.Exhausted:
            delay=upload_budget.seconds_until_budget_window()+random.uniform(0,upload_budget.BUDGET_JITTER)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''INSERT INTO config(key,value) VALUES('bot_bootstrap_report_retry_after',$1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time()+delay)))
            except Exception: pass
            await asyncio.sleep(delay)
        except NotReady: await asyncio.sleep(600)
        except Exception as e:
            log.info('[bot-bootstrap] report deferred: %s',str(e)[:160])
            delay=INTERVAL+random.uniform(0,3600)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''INSERT INTO config(key,value) VALUES('bot_bootstrap_report_retry_after',$1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time()+delay)))
            except Exception: pass
            await asyncio.sleep(delay)
