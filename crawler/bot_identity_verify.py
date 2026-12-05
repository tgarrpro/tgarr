"""Corroborate public bot identities without starting or messaging bots."""
import asyncio
import random
import re
import time
import upload_budget
import bot_links
from bot_resource_verify import budgeted_post

MAX_TASKS=20
INTERVAL=24*3600
_NAME=re.compile(r'^[a-z][a-z0-9_]{0,31}$')


async def flush(pool,post,limit,uuid):
    async with pool.acquire() as conn:
        rows=await conn.fetch('SELECT alias,bot_id,title FROM bot_identity_observation_outbox ORDER BY created_at LIMIT $1',MAX_TASKS)
    if not rows: return 0
    entries=[{'alias':r['alias'],'bot_id':r['bot_id'],'title':r['title']} for r in rows]
    result=await budgeted_post(pool,post,limit,'/api/v1/bots/identity-observations',
                               {'instance_uuid':uuid,'entries':entries})
    if type(result.get('count')) is not int or result['count']!=len(rows):
        raise ValueError('invalid identity acknowledgement')
    async with pool.acquire() as conn:
        await conn.executemany('DELETE FROM bot_identity_observation_outbox WHERE alias=$1 AND bot_id=$2 AND title=$3',
                               [(r['alias'],r['bot_id'],r['title']) for r in rows])
    return len(rows)


async def verify_once(pool,client,limited_call,post,limit,uuid):
    async with pool.acquire() as conn:
        after=await conn.fetchval("SELECT value FROM config WHERE key='bot_identity_verify_cursor'") or ''
    if not isinstance(after,str) or (after and not _NAME.fullmatch(after)): after=''
    result=await budgeted_post(pool,post,limit,'/api/v1/bots/identity-tasks',
                               {'instance_uuid':uuid,'after':after})
    aliases=result.get('aliases')
    if not isinstance(aliases,list) or len(aliases)>MAX_TASKS:
        raise ValueError('invalid identity tasks')
    previous=after
    for alias in aliases:
        if not isinstance(alias,str) or not _NAME.fullmatch(alias) or alias<=previous:
            raise ValueError('invalid identity cursor')
        previous=alias
    observations=[]
    for alias in aliases:
        try:
            user=await asyncio.wait_for(limited_call('resolveUsername',lambda:client.get_users(alias),username=alias),timeout=60)
        except Exception:
            continue
        bot_id=getattr(user,'id',None)
        first=getattr(user,'first_name',None) or ''
        last=getattr(user,'last_name',None) or ''
        if (getattr(user,'is_bot',None) is not True or getattr(user,'is_deleted',False)
                or type(bot_id) is not int or not 0<bot_id<2**63
                or not isinstance(first,str) or not isinstance(last,str)):
            continue
        title=(' '.join((first,last))).strip()
        if bot_links.safe_title(title):
            observations.append((alias,bot_id,title))
    async with pool.acquire() as conn:
        async with conn.transaction():
            if observations:
                await conn.executemany('''INSERT INTO bot_identity_observation_outbox(alias,bot_id,title)
                    VALUES($1,$2,$3) ON CONFLICT(alias) DO NOTHING''',observations)
            await conn.execute('''INSERT INTO config(key,value) VALUES('bot_identity_verify_cursor',$1)
                ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',previous if aliases else '')
    if observations: await flush(pool,post,limit,uuid)
    return len(observations)


async def worker(pool,client,limited_call,post,limit,log):
    await asyncio.sleep(random.uniform(180,600))
    while True:
        try:
            async with pool.acquire() as conn:
                uuid=await conn.fetchval("SELECT value FROM config WHERE key='instance_uuid'")
                last=await conn.fetchval("SELECT value FROM config WHERE key='bot_identity_verify_checked_at'")
                retry=await conn.fetchval("SELECT value FROM config WHERE key='bot_identity_verify_retry_after'")
            if not uuid:
                await asyncio.sleep(600)
                continue
            try: last=int(last or 0)
            except (ValueError,TypeError): last=0
            try: retry=int(retry or 0)
            except (ValueError,TypeError): retry=0
            now=time.time()
            if now<retry<=now+INTERVAL+3600:
                await asyncio.sleep(retry-now)
                continue
            if last>now+300: last=0
            if last and now-last<INTERVAL:
                await asyncio.sleep(INTERVAL-max(0,now-last)+random.uniform(0,3600))
                continue
            if await flush(pool,post,limit,uuid):
                await asyncio.sleep(300)
                continue
            await verify_once(pool,client,limited_call,post,limit,uuid)
            async with pool.acquire() as conn:
                await conn.execute('''INSERT INTO config(key,value) VALUES('bot_identity_verify_checked_at',$1)
                    ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time())))
                await conn.execute("DELETE FROM config WHERE key='bot_identity_verify_retry_after'")
            await asyncio.sleep(INTERVAL+random.uniform(0,3600))
        except upload_budget.Exhausted:
            await asyncio.sleep(900)
        except Exception as e:
            log.info('[bot-identity] deferred: %s',str(e)[:160])
            delay=INTERVAL+random.uniform(0,3600)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''INSERT INTO config(key,value) VALUES('bot_identity_verify_retry_after',$1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time()+delay)))
            except Exception:
                pass
            await asyncio.sleep(delay)
