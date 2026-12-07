"""Report explicit public bot deactivation, never account access failures."""
import asyncio
import hashlib
import random
import re
import time
import upload_budget
from bot_resource_verify import budgeted_post

MAX_TASKS=20
MAX_BOTS=50
INTERVAL=24*3600
_NAME=re.compile(r'^[a-z][a-z0-9_]{0,31}$')


async def flush(pool,post,limit,uuid):
    async with pool.acquire() as conn:
        rows=await conn.fetch('SELECT bot_id,health_version,verdict FROM bot_identity_health_outbox ORDER BY created_at LIMIT $1',MAX_TASKS)
    if not rows: return 0
    entries=[{'bot_id':r['bot_id'],'health_version':r['health_version'],'verdict':r['verdict']} for r in rows]
    result=await budgeted_post(pool,post,limit,'/api/v1/bots/health-observations',{'instance_uuid':uuid,'entries':entries})
    if type(result.get('count')) is not int or result['count']!=len(rows): raise ValueError('invalid bot health acknowledgement')
    async with pool.acquire() as conn:
        await conn.executemany('DELETE FROM bot_identity_health_outbox WHERE bot_id=$1 AND health_version=$2 AND verdict=$3',
                               [(r['bot_id'],r['health_version'],r['verdict']) for r in rows])
    return len(rows)


async def verify_once(pool,client,limited_call,post,limit,uuid,account=None):
    if type(account) is not int or not 0<account<2**63:return 0
    async with pool.acquire() as conn:
        cursor=await conn.fetchval("SELECT value FROM config WHERE key='bot_identity_health_directory_cursor'")
        try: cursor=int(cursor or 0)
        except (ValueError,TypeError): cursor=0
        bots=await conn.fetch("SELECT bot_id,username FROM bot_index_bots WHERE verified AND health='live' AND verification_scope='central' AND bot_id>$1 AND EXISTS(SELECT 1 FROM bot_index_subscriptions sub WHERE sub.bot_id=bot_index_bots.bot_id AND sub.account_id=$3) ORDER BY bot_id LIMIT $2",cursor,MAX_BOTS,account)
        if not bots and cursor:
            bots=await conn.fetch("SELECT bot_id,username FROM bot_index_bots WHERE verified AND health='live' AND verification_scope='central' AND EXISTS(SELECT 1 FROM bot_index_subscriptions sub WHERE sub.bot_id=bot_index_bots.bot_id AND sub.account_id=$2) ORDER BY bot_id LIMIT $1",MAX_BOTS,account)
        if not bots: return 0
        names={r['bot_id']:r['username'] for r in bots}
        ids=list(names)
        cursor_key='bot_identity_health_tasks_'+hashlib.sha256(','.join(map(str,ids)).encode()).hexdigest()[:16]
        after=await conn.fetchval('SELECT value FROM config WHERE key=$1',cursor_key)
        try: after=int(after or 0)
        except (ValueError,TypeError): after=0
        if not 0<=after<2**63: after=0
    result=await budgeted_post(pool,post,limit,'/api/v1/bots/health-tasks',{'instance_uuid':uuid,'bot_ids':ids,'after':after})
    tasks=result.get('tasks')
    if not isinstance(tasks,list) or len(tasks)>MAX_TASKS: raise ValueError('invalid bot health tasks')
    previous=after
    for task in tasks:
        if not isinstance(task,dict): raise ValueError('invalid bot health task')
        bot,version,name=task.get('bot_id'),task.get('health_version'),task.get('username')
        if (type(bot) is not int or not previous<bot<2**63 or bot not in names
                or type(version) is not int or not 0<=version<2**63
                or not isinstance(name,str) or not _NAME.fullmatch(name) or names[bot]!=name):
            raise ValueError('invalid bot health task')
        previous=bot
    observations=[]
    for task in tasks:
        bot,version,name=task['bot_id'],task['health_version'],task['username']
        async with pool.acquire() as conn:
            subscribed=await conn.fetchval('''SELECT 1 FROM bot_index_subscriptions s JOIN bot_index_bots b ON b.bot_id=s.bot_id
                WHERE s.account_id=$1 AND b.bot_id=$2 AND b.verified AND b.health='live' ''',account,bot)
        if not subscribed:continue
        try:
            try:
                user=await asyncio.wait_for(limited_call('get_chat',lambda:client.get_users(bot)),timeout=60)
            except Exception:
                user=await asyncio.wait_for(limited_call('resolveUsername',lambda:client.get_users(name),username=name),timeout=60)
        except Exception:
            continue
        if getattr(user,'id',None)!=bot: continue
        if getattr(user,'is_deleted',False) is True:
            observations.append((bot,version,'deactivated'))
        elif getattr(user,'is_bot',None) is True:
            observations.append((bot,version,'alive'))
    async with pool.acquire() as conn:
        async with conn.transaction():
            if observations:
                await conn.executemany('''INSERT INTO bot_identity_health_outbox(bot_id,health_version,verdict)
                    VALUES($1,$2,$3) ON CONFLICT(bot_id,health_version) DO NOTHING''',observations)
            await conn.execute('''INSERT INTO config(key,value) VALUES('bot_identity_health_directory_cursor',$1)
                ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(ids[-1]))
            await conn.execute('''INSERT INTO config(key,value) VALUES($1,$2)
                ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',cursor_key,str(previous if tasks else 0))
    if observations: await flush(pool,post,limit,uuid)
    return len(observations)


async def worker(pool,client,limited_call,post,limit,log,account=None):
    await asyncio.sleep(random.uniform(180,600))
    while True:
        try:
            async with pool.acquire() as conn:
                uuid=await conn.fetchval("SELECT value FROM config WHERE key='instance_uuid'")
                last=await conn.fetchval("SELECT value FROM config WHERE key='bot_identity_health_checked_at'")
                retry=await conn.fetchval("SELECT value FROM config WHERE key='bot_identity_health_retry_after'")
            if not uuid:
                await asyncio.sleep(600); continue
            try: last=int(last or 0)
            except (ValueError,TypeError): last=0
            try: retry=int(retry or 0)
            except (ValueError,TypeError): retry=0
            now=time.time()
            if now<retry<=now+INTERVAL+3600:
                await asyncio.sleep(retry-now); continue
            if last>now+300: last=0
            if last and now-last<INTERVAL:
                await asyncio.sleep(INTERVAL-max(0,now-last)+random.uniform(0,3600)); continue
            if await flush(pool,post,limit,uuid):
                await asyncio.sleep(300); continue
            await verify_once(pool,client,limited_call,post,limit,uuid,account=account)
            async with pool.acquire() as conn:
                await conn.execute('''INSERT INTO config(key,value) VALUES('bot_identity_health_checked_at',$1)
                    ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time())))
                await conn.execute("DELETE FROM config WHERE key='bot_identity_health_retry_after'")
            await asyncio.sleep(INTERVAL+random.uniform(0,3600))
        except upload_budget.Exhausted:
            await asyncio.sleep(900)
        except Exception as e:
            log.info('[bot-identity-health] deferred: %s',str(e)[:160])
            delay=INTERVAL+random.uniform(0,3600)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''INSERT INTO config(key,value) VALUES('bot_identity_health_retry_after',$1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time()+delay)))
            except Exception: pass
            await asyncio.sleep(delay)
