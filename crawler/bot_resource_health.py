"""Recheck public message locations; access failures are not death evidence."""
import asyncio
import hashlib
import random
import time
import bot_links
import bot_peers
import bot_resource_verify
import upload_budget
from bot_resource_verify import budgeted_post

MAX_TASKS=20
MAX_BOTS=50
INTERVAL=24*3600


async def flush(pool,post,limit,uuid):
    async with pool.acquire() as conn:
        rows=await conn.fetch('SELECT location_id,health_version,verdict,message_digest FROM bot_resource_health_outbox ORDER BY created_at LIMIT $1',MAX_TASKS)
    if not rows: return 0
    entries=[{'location_id':r['location_id'],'health_version':r['health_version'],'verdict':r['verdict'],'message_digest':r['message_digest']} for r in rows]
    result=await budgeted_post(pool,post,limit,'/api/v1/bots/resources/health-observations',{'instance_uuid':uuid,'entries':entries})
    if type(result.get('count')) is not int or result['count']!=len(rows): raise ValueError('invalid health acknowledgement')
    async with pool.acquire() as conn:
        await conn.executemany('DELETE FROM bot_resource_health_outbox WHERE location_id=$1 AND health_version=$2 AND verdict=$3',
                               [(r['location_id'],r['health_version'],r['verdict']) for r in rows])
    return len(rows)


def validate_task(raw):
    base=bot_resource_verify.validate_task(raw)
    location,version=raw.get('location_id'),raw.get('health_version')
    if type(location) is not int or not 0<location<2**63 or type(version) is not int or not 0<=version<2**63:
        raise ValueError('invalid health task')
    return (location,version,*base)


async def verify_once(pool,client,limited_call,post,limit,uuid,resolve=bot_peers.resolve_source,account=None):
    if type(account) is not int or not 0<account<2**63:return 0
    async with pool.acquire() as conn:
        cursor=await conn.fetchval("SELECT value FROM config WHERE key='bot_health_directory_cursor'")
        try: cursor=int(cursor or 0)
        except (ValueError,TypeError): cursor=0
        bots=await conn.fetch("SELECT bot_id FROM bot_index_bots WHERE verified AND health='live' AND verification_scope='central' AND bot_id>$1 AND EXISTS(SELECT 1 FROM bot_index_subscriptions sub WHERE sub.bot_id=bot_index_bots.bot_id AND sub.account_id=$3) ORDER BY bot_id LIMIT $2",cursor,MAX_BOTS,account)
        if not bots and cursor:
            bots=await conn.fetch("SELECT bot_id FROM bot_index_bots WHERE verified AND health='live' AND verification_scope='central' AND EXISTS(SELECT 1 FROM bot_index_subscriptions sub WHERE sub.bot_id=bot_index_bots.bot_id AND sub.account_id=$2) ORDER BY bot_id LIMIT $1",MAX_BOTS,account)
        if not bots: return 0
        bot_ids=[r['bot_id'] for r in bots]
        cursor_key='bot_health_tasks_'+hashlib.sha256(','.join(map(str,bot_ids)).encode()).hexdigest()[:16]
        after=await conn.fetchval('SELECT value FROM config WHERE key=$1',cursor_key)
        try: after=int(after or 0)
        except (ValueError,TypeError): after=0
        if not 0<=after<2**63: after=0
    result=await budgeted_post(pool,post,limit,'/api/v1/bots/resources/health-tasks',
                               {'instance_uuid':uuid,'bot_ids':bot_ids,'after':after})
    raw_tasks=result.get('tasks')
    if not isinstance(raw_tasks,list) or len(raw_tasks)>MAX_TASKS: raise ValueError('invalid health tasks')
    grouped={}; next_after=after
    for raw in raw_tasks:
        task=validate_task(raw)
        if task[0]<=next_after or task[2] not in bot_ids: raise ValueError('invalid health cursor')
        next_after=task[0]
        grouped.setdefault((task[4],task[5],task[7],task[8]),[]).append(task)
    observations=[]
    for (chat,sender,chat_name,sender_name),tasks in grouped.items():
        async with pool.acquire() as conn:
            rows=await conn.fetch('''SELECT b.bot_id,a.alias FROM bot_index_public_sources s
                JOIN bot_index_bots b ON b.bot_id=s.bot_id AND b.verified AND b.health='live'
                JOIN bot_index_bot_aliases a ON a.bot_id=b.bot_id
                JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id AND sub.account_id=$5
                WHERE s.chat_id=$1 AND s.sender_id=$2 AND s.chat_username=$3 AND s.sender_username=$4''',
                chat,sender,chat_name,sender_name,account)
        allowed={r['alias']:r['bot_id'] for r in rows}
        tasks=[task for task in tasks if task[2] in allowed.values()]
        if not tasks: continue
        try:
            await asyncio.wait_for(resolve(client,limited_call,chat,chat_name,sender,sender_name),timeout=60)
            ids=list(dict.fromkeys(task[6] for task in tasks))
            messages=await asyncio.wait_for(limited_call('get_messages',lambda:client.get_messages(chat,ids)),timeout=60)
        except Exception:
            continue
        if not isinstance(messages,(list,tuple)): messages=[messages]
        by_id={getattr(m,'id',None):m for m in messages if m is not None}
        access_proven=any(getattr(m,'empty',False) is not True
                          and getattr(getattr(m,'chat',None),'id',None)==chat
                          and getattr(getattr(m,'from_user',None),'id',None)==sender
                          for m in messages if m is not None)
        for location,version,bot,start,_,_,msg,_,_ in tasks:
            message=by_id.get(msg)
            if message is None: continue
            if getattr(message,'empty',False) is True:
                if access_proven: observations.append((location,version,'absent',None))
                continue
            if getattr(getattr(message,'chat',None),'id',None)!=chat: continue
            if getattr(getattr(message,'from_user',None),'id',None)!=sender:
                observations.append((location,version,'absent',None)); continue
            entries=bot_links.extract_message(message,allowed)
            found=any(e['bot_id']==bot and e['start']==start for e in entries)
            observations.append((location,version,'present' if found else 'absent',bot_links.message_digest(message) if found else None))
    async with pool.acquire() as conn:
        async with conn.transaction():
            if observations:
                await conn.executemany('''INSERT INTO bot_resource_health_outbox(location_id,health_version,verdict,message_digest)
                    VALUES($1,$2,$3,$4) ON CONFLICT(location_id,health_version) DO NOTHING''',observations)
            await conn.execute('''INSERT INTO config(key,value) VALUES('bot_health_directory_cursor',$1)
                ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(bot_ids[-1]))
            await conn.execute('''INSERT INTO config(key,value) VALUES($1,$2)
                ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',cursor_key,str(next_after if raw_tasks else 0))
    if observations: await flush(pool,post,limit,uuid)
    return len(observations)


async def worker(pool,client,limited_call,post,limit,log,account=None):
    await asyncio.sleep(random.uniform(180,600))
    while True:
        try:
            async with pool.acquire() as conn:
                uuid=await conn.fetchval("SELECT value FROM config WHERE key='instance_uuid'")
                last=await conn.fetchval("SELECT value FROM config WHERE key='bot_health_checked_at'")
                retry=await conn.fetchval("SELECT value FROM config WHERE key='bot_health_retry_after'")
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
                await conn.execute('''INSERT INTO config(key,value) VALUES('bot_health_checked_at',$1)
                    ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time())))
                await conn.execute("DELETE FROM config WHERE key='bot_health_retry_after'")
            await asyncio.sleep(INTERVAL+random.uniform(0,3600))
        except upload_budget.Exhausted:
            await asyncio.sleep(900)
        except Exception as e:
            log.info('[bot-health] deferred: %s',str(e)[:160])
            delay=INTERVAL+random.uniform(0,3600)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''INSERT INTO config(key,value) VALUES('bot_health_retry_after',$1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time()+delay)))
            except Exception: pass
            await asyncio.sleep(delay)
