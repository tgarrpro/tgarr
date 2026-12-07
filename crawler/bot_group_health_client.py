"""Check whole public messages with one small fingerprint per message."""
import asyncio
import hashlib
import random
import re
import time
import bot_links
import bot_peers
import upload_budget
from bot_resource_verify import budgeted_post

MAX_TASKS=20
MAX_BOTS=50
INTERVAL=24*3600
_NAME=re.compile(r'^[a-z][a-z0-9_]{0,31}$')


async def flush(pool,post,limit,uuid):
    async with pool.acquire() as conn:
        rows=await conn.fetch('SELECT group_id,health_version,message_digest FROM bot_group_health_outbox ORDER BY created_at LIMIT $1',MAX_TASKS)
    if not rows: return 0
    result=await budgeted_post(pool,post,limit,'/api/v1/bots/resources/group-health-observations',
                               {'instance_uuid':uuid,'entries':[dict(r) for r in rows]})
    if type(result.get('count')) is not int or result['count']!=len(rows): raise ValueError('invalid group health acknowledgement')
    async with pool.acquire() as conn:
        await conn.executemany('DELETE FROM bot_group_health_outbox WHERE group_id=$1 AND health_version=$2 AND message_digest=$3',
                               [(r['group_id'],r['health_version'],r['message_digest']) for r in rows])
    return len(rows)


def validate(task,after,bots):
    if not isinstance(task,dict): raise ValueError('invalid group health task')
    gid,version,bot,chat,sender,msg=(task.get(k) for k in ('group_id','health_version','bot_id','chat_id','sender_id','message_id'))
    cn,sn=task.get('chat_username'),task.get('sender_username')
    if (type(gid) is not int or not after<gid<2**63 or type(version) is not int or not 0<=version<2**63
            or type(bot) is not int or bot not in bots or type(chat) is not int or not -(2**63)<chat<0
            or type(sender) is not int or not 0<sender<2**63 or type(msg) is not int or not 0<msg<2**31
            or not isinstance(cn,str) or not _NAME.fullmatch(cn) or not isinstance(sn,str) or not _NAME.fullmatch(sn)):
        raise ValueError('invalid group health task')
    return gid,version,bot,chat,cn,sender,sn,msg


async def verify_once(pool,client,limited_call,post,limit,uuid,resolve=bot_peers.resolve_source,account=None):
    if type(account) is not int or not 0<account<2**63:return 0
    async with pool.acquire() as conn:
        cursor=await conn.fetchval("SELECT value FROM config WHERE key='bot_group_health_directory_cursor'")
        try: cursor=int(cursor or 0)
        except (ValueError,TypeError): cursor=0
        bots=await conn.fetch("SELECT bot_id FROM bot_index_bots WHERE verified AND health='live' AND verification_scope='central' AND bot_id>$1 AND EXISTS(SELECT 1 FROM bot_index_subscriptions sub WHERE sub.bot_id=bot_index_bots.bot_id AND sub.account_id=$3) ORDER BY bot_id LIMIT $2",cursor,MAX_BOTS,account)
        if not bots and cursor:
            bots=await conn.fetch("SELECT bot_id FROM bot_index_bots WHERE verified AND health='live' AND verification_scope='central' AND EXISTS(SELECT 1 FROM bot_index_subscriptions sub WHERE sub.bot_id=bot_index_bots.bot_id AND sub.account_id=$2) ORDER BY bot_id LIMIT $1",MAX_BOTS,account)
        if not bots: return 0
        ids=[r['bot_id'] for r in bots]
        key='bot_group_health_tasks_'+hashlib.sha256(','.join(map(str,ids)).encode()).hexdigest()[:16]
        raw=await conn.fetchval('SELECT value FROM config WHERE key=$1',key)
        try: after=int(raw or 0)
        except (ValueError,TypeError): after=0
        if not 0<=after<2**63: after=0
    response=await budgeted_post(pool,post,limit,'/api/v1/bots/resources/group-health-tasks',
                                 {'instance_uuid':uuid,'bot_ids':ids,'after':after})
    raw_tasks=response.get('tasks')
    if not isinstance(raw_tasks,list) or len(raw_tasks)>MAX_TASKS: raise ValueError('invalid group health tasks')
    grouped={}; last=after
    for raw in raw_tasks:
        task=validate(raw,last,ids); last=task[0]
        grouped.setdefault((task[2],task[3],task[4],task[5],task[6]),[]).append(task)
    observed=[]
    for (bot,chat,cn,sender,sn),group in grouped.items():
        async with pool.acquire() as conn:
            eligible=await conn.fetchval('''SELECT 1 FROM bot_index_public_sources s JOIN bot_index_bots b ON b.bot_id=s.bot_id
                JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id AND sub.account_id=$6
                WHERE s.bot_id=$1 AND s.chat_id=$2 AND s.sender_id=$3 AND s.chat_username=$4 AND s.sender_username=$5
                  AND b.verified AND b.health='live' ''',bot,chat,sender,cn,sn,account)
        if not eligible: continue
        try:
            await asyncio.wait_for(resolve(client,limited_call,chat,cn,sender,sn),60)
            messages=await asyncio.wait_for(limited_call('get_messages',lambda:client.get_messages(chat,[x[7] for x in group])),60)
        except Exception: continue
        if not isinstance(messages,(tuple,list)): messages=[messages]
        by_id={getattr(m,'id',None):m for m in messages if m is not None}
        for gid,version,_,_,_,_,_,mid in group:
            msg=by_id.get(mid)
            if (msg is None or getattr(msg,'empty',False) is True or getattr(getattr(msg,'chat',None),'id',None)!=chat
                    or getattr(getattr(msg,'from_user',None),'id',None)!=sender): continue
            digest=bot_links.message_digest(msg)
            if digest: observed.append((gid,version,digest))
    async with pool.acquire() as conn:
        async with conn.transaction():
            if observed: await conn.executemany('''INSERT INTO bot_group_health_outbox(group_id,health_version,message_digest)
                VALUES($1,$2,$3) ON CONFLICT(group_id,health_version) DO NOTHING''',observed)
            await conn.execute('''INSERT INTO config(key,value) VALUES('bot_group_health_directory_cursor',$1)
                ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(ids[-1]))
            await conn.execute('''INSERT INTO config(key,value) VALUES($1,$2)
                ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',key,str(last if raw_tasks else 0))
    if observed: await flush(pool,post,limit,uuid)
    return len(observed)


async def worker(pool,client,limited_call,post,limit,log,account=None):
    await asyncio.sleep(random.uniform(180,600))
    while True:
        try:
            async with pool.acquire() as conn:
                uuid=await conn.fetchval("SELECT value FROM config WHERE key='instance_uuid'")
                raw=await conn.fetchval("SELECT value FROM config WHERE key='bot_group_health_checked_at'")
                retry=await conn.fetchval("SELECT value FROM config WHERE key='bot_group_health_retry_after'")
            if not uuid: await asyncio.sleep(600); continue
            try: last=int(raw or 0)
            except (ValueError,TypeError): last=0
            try: retry=int(retry or 0)
            except (ValueError,TypeError): retry=0
            now=time.time()
            if now<retry<=now+INTERVAL+3600: await asyncio.sleep(retry-now); continue
            if last>now+300: last=0
            if last and now-last<INTERVAL:
                await asyncio.sleep(INTERVAL-max(0,now-last)+random.uniform(0,3600)); continue
            if await flush(pool,post,limit,uuid): await asyncio.sleep(300); continue
            await verify_once(pool,client,limited_call,post,limit,uuid,account=account)
            async with pool.acquire() as conn:
                await conn.execute('''INSERT INTO config(key,value) VALUES('bot_group_health_checked_at',$1)
                    ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time())))
                await conn.execute("DELETE FROM config WHERE key='bot_group_health_retry_after'")
            await asyncio.sleep(INTERVAL+random.uniform(0,3600))
        except upload_budget.Exhausted: await asyncio.sleep(900)
        except Exception as e:
            log.info('[bot-group-health] deferred: %s',str(e)[:160])
            delay=INTERVAL+random.uniform(0,3600)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''INSERT INTO config(key,value) VALUES('bot_group_health_retry_after',$1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time()+delay)))
            except Exception: pass
            await asyncio.sleep(delay)
