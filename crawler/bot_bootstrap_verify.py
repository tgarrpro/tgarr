"""Verify first-source candidates without joining groups or messaging bots."""
import asyncio
import random
import re
import time
import bot_links
import bot_peers
from bot_resource_verify import budgeted_post

MAX_TASKS=20
INTERVAL=24*3600
_NAME=re.compile(r'^[a-z][a-z0-9_]{0,31}$')
_START=re.compile(r'^[A-Za-z0-9_-]{1,64}$')


async def flush(pool,post,limit,uuid):
    async with pool.acquire() as conn:
        rows=await conn.fetch('SELECT candidate_id,target_bot_id,title FROM bot_bootstrap_observation_outbox ORDER BY created_at LIMIT $1',MAX_TASKS)
    if not rows: return 0
    entries=[dict(r) for r in rows]
    reply=await budgeted_post(pool,post,limit,'/api/v1/bots/bootstrap/observations',{'instance_uuid':uuid,'entries':entries})
    if type(reply.get('count')) is not int or reply['count']!=len(rows): raise ValueError('invalid bootstrap acknowledgement')
    async with pool.acquire() as conn:
        await conn.executemany('DELETE FROM bot_bootstrap_observation_outbox WHERE candidate_id=$1 AND target_bot_id=$2 AND title=$3',
            [(r['candidate_id'],r['target_bot_id'],r['title']) for r in rows])
    return len(rows)


def validate(task,after):
    if not isinstance(task,dict): raise ValueError('invalid bootstrap task')
    cid,chat,sender,msg,target=(task.get(k) for k in ('candidate_id','chat_id','sender_id','message_id','target_bot_id'))
    cn,sn,alias,start=(task.get(k) for k in ('chat_username','sender_username','alias','start'))
    if (type(cid) is not int or not after<cid<2**63 or type(chat) is not int or not -(2**63)<chat<0
            or type(sender) is not int or not 0<sender<2**63 or type(target) is not int or not 0<target<2**63
            or type(msg) is not int or not 0<msg<2**31 or any(not isinstance(x,str) or not _NAME.fullmatch(x) for x in (cn,sn,alias))
            or not isinstance(start,str) or not _START.fullmatch(start)):
        raise ValueError('invalid bootstrap task')
    return cid,chat,cn,sender,sn,msg,alias,start,target


async def verify_once(pool,client,limited_call,post,limit,uuid,resolve=bot_peers.resolve_source):
    async with pool.acquire() as conn:
        raw=await conn.fetchval("SELECT value FROM config WHERE key='bot_bootstrap_verify_cursor'")
    try: after=int(raw or 0)
    except (ValueError,TypeError): after=0
    if not 0<=after<2**63: after=0
    reply=await budgeted_post(pool,post,limit,'/api/v1/bots/bootstrap/verification-tasks',{'instance_uuid':uuid,'after':after})
    tasks=reply.get('tasks')
    if not isinstance(tasks,list) or len(tasks)>MAX_TASKS: raise ValueError('invalid bootstrap tasks')
    groups={}; next_after=after
    for raw in tasks:
        task=validate(raw,next_after); next_after=task[0]
        groups.setdefault((task[1],task[2],task[3],task[4],task[6],task[8]),[]).append(task)
    observations=[]
    for (chat,cn,sender,sn,alias,target),group in groups.items():
        try:
            user=await asyncio.wait_for(limited_call('resolveUsername',lambda:client.get_users(alias),username=alias),60)
            if getattr(user,'is_bot',None) is not True or getattr(user,'id',None)!=target: continue
            await asyncio.wait_for(resolve(client,limited_call,chat,cn,sender,sn),60)
            ids=list(dict.fromkeys(t[5] for t in group))
            messages=await asyncio.wait_for(limited_call('get_messages',lambda:client.get_messages(chat,ids)),60)
        except Exception: continue
        if not isinstance(messages,(list,tuple)): messages=[messages]
        by_id={getattr(m,'id',None):m for m in messages if m is not None}
        for cid,_,_,_,_,msg,_,start,_ in group:
            message=by_id.get(msg)
            if (message is None or getattr(getattr(message,'chat',None),'id',None)!=chat
                    or getattr(getattr(message,'from_user',None),'id',None)!=sender): continue
            match=next((e for e in bot_links.extract_message(message,{alias:target}) if e['start']==start),None)
            if match and bot_links.safe_title(match['title']): observations.append((cid,target,match['title'].strip()))
    async with pool.acquire() as conn:
        async with conn.transaction():
            if observations: await conn.executemany('''INSERT INTO bot_bootstrap_observation_outbox(candidate_id,target_bot_id,title)
                VALUES($1,$2,$3) ON CONFLICT(candidate_id,target_bot_id) DO NOTHING''',observations)
            await conn.execute('''INSERT INTO config(key,value) VALUES('bot_bootstrap_verify_cursor',$1)
                ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(next_after if tasks else 0))
    if observations: await flush(pool,post,limit,uuid)
    return len(observations)


async def worker(pool,client,limited_call,post,limit,log):
    await asyncio.sleep(random.uniform(180,600))
    while True:
        try:
            async with pool.acquire() as conn:
                uuid=await conn.fetchval("SELECT value FROM config WHERE key='instance_uuid'")
                raw=await conn.fetchval("SELECT value FROM config WHERE key='bot_bootstrap_verify_checked_at'")
                retry=await conn.fetchval("SELECT value FROM config WHERE key='bot_bootstrap_verify_retry_after'")
            if not uuid: await asyncio.sleep(600); continue
            try: last=int(raw or 0)
            except (ValueError,TypeError): last=0
            try: retry=int(retry or 0)
            except (ValueError,TypeError): retry=0
            now=time.time()
            if now<retry<=now+INTERVAL+3600:
                await asyncio.sleep(retry-now); continue
            if last>now+300: last=0
            if last and now-last<INTERVAL:
                await asyncio.sleep(INTERVAL-max(0,now-last)+random.uniform(0,3600)); continue
            if await flush(pool,post,limit,uuid): await asyncio.sleep(300); continue
            await verify_once(pool,client,limited_call,post,limit,uuid)
            async with pool.acquire() as conn:
                await conn.execute('''INSERT INTO config(key,value) VALUES('bot_bootstrap_verify_checked_at',$1)
                    ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time())))
                await conn.execute("DELETE FROM config WHERE key='bot_bootstrap_verify_retry_after'")
            await asyncio.sleep(INTERVAL+random.uniform(0,3600))
        except Exception as e:
            log.info('[bot-bootstrap] verify deferred: %s',str(e)[:160])
            delay=INTERVAL+random.uniform(0,3600)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''INSERT INTO config(key,value) VALUES('bot_bootstrap_verify_retry_after',$1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time()+delay)))
            except Exception: pass
            await asyncio.sleep(delay)
