"""Corroborate bot/source hints by reading only verified public messages."""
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
_START=re.compile(r'^[A-Za-z0-9_-]{1,64}$')


async def flush(pool,post,limit,uuid):
    async with pool.acquire() as conn:
        rows=await conn.fetch('''SELECT alias,start_payload,source_bot_id,target_bot_id,chat_id,sender_id,message_id,title
            FROM bot_source_observation_outbox ORDER BY created_at LIMIT $1''',MAX_TASKS)
    if not rows: return 0
    entries=[{'alias':r['alias'],'start':r['start_payload'],'source_bot_id':r['source_bot_id'],
              'chat_id':r['chat_id'],'sender_id':r['sender_id'],'message_id':r['message_id'],'title':r['title']} for r in rows]
    result=await budgeted_post(pool,post,limit,'/api/v1/bots/sources/observations',
        {'instance_uuid':uuid,'entries':entries,'target_bot_ids':[r['target_bot_id'] for r in rows]})
    if type(result.get('count')) is not int or result['count']!=len(rows): raise ValueError('invalid source observation acknowledgement')
    async with pool.acquire() as conn:
        await conn.executemany('''DELETE FROM bot_source_observation_outbox WHERE alias=$1 AND start_payload=$2
            AND source_bot_id=$3 AND target_bot_id=$4 AND chat_id=$5 AND sender_id=$6 AND message_id=$7 AND title=$8''',
            [(r['alias'],r['start_payload'],r['source_bot_id'],r['target_bot_id'],r['chat_id'],r['sender_id'],r['message_id'],r['title']) for r in rows])
    return len(rows)


def validate_task(task):
    if not isinstance(task,dict): raise ValueError('invalid source task')
    cid,owner,target,chat,sender,msg=(task.get(k) for k in ('candidate_id','source_bot_id','target_bot_id','chat_id','sender_id','message_id'))
    alias,start,chat_name,sender_name=(task.get(k) for k in ('alias','start','chat_username','sender_username'))
    if (type(cid) is not int or not 0<cid<2**63 or type(owner) is not int or not 0<owner<2**63
            or type(target) is not int or not 0<target<2**63 or type(chat) is not int or not -(2**63)<chat<0
            or type(sender) is not int or not 0<sender<2**63 or type(msg) is not int or not 0<msg<2**31
            or not isinstance(alias,str) or not _NAME.fullmatch(alias) or not isinstance(start,str) or not _START.fullmatch(start)
            or not isinstance(chat_name,str) or not _NAME.fullmatch(chat_name)
            or not isinstance(sender_name,str) or not _NAME.fullmatch(sender_name)):
        raise ValueError('invalid source task')
    return (cid,alias,start,owner,target,chat,sender,msg,chat_name,sender_name)


async def verify_once(pool,client,limited_call,post,limit,uuid,resolve=bot_peers.resolve_source):
    async with pool.acquire() as conn:
        cursor=await conn.fetchval("SELECT value FROM config WHERE key='bot_source_verify_directory_cursor'")
        try: cursor=int(cursor or 0)
        except (ValueError,TypeError): cursor=0
        bots=await conn.fetch("SELECT bot_id FROM bot_index_bots WHERE verified AND health='live' AND bot_id>$1 ORDER BY bot_id LIMIT $2",cursor,MAX_BOTS)
        if not bots and cursor:
            bots=await conn.fetch("SELECT bot_id FROM bot_index_bots WHERE verified AND health='live' ORDER BY bot_id LIMIT $1",MAX_BOTS)
        if not bots: return 0
        bot_ids=[r['bot_id'] for r in bots]
        cursor_key='bot_source_verify_tasks_'+hashlib.sha256(','.join(map(str,bot_ids)).encode()).hexdigest()[:16]
        raw_after=await conn.fetchval('SELECT value FROM config WHERE key=$1',cursor_key)
        try: after=int(raw_after or 0)
        except (ValueError,TypeError): after=0
        if not 0<=after<2**63: after=0
    result=await budgeted_post(pool,post,limit,'/api/v1/bots/sources/verification-tasks',
                               {'instance_uuid':uuid,'bot_ids':bot_ids,'after':after})
    raw_tasks=result.get('tasks')
    if not isinstance(raw_tasks,list) or len(raw_tasks)>MAX_TASKS: raise ValueError('invalid source tasks')
    grouped={}; next_after=after
    for raw in raw_tasks:
        task=validate_task(raw)
        if task[0]<=next_after or task[3] not in bot_ids: raise ValueError('invalid source cursor')
        next_after=task[0]
        grouped.setdefault((task[3],task[4],task[5],task[6],task[8],task[9],task[1]),[]).append(task)
    observations=[]
    for (owner,target,chat,sender,chat_name,sender_name,alias), tasks in grouped.items():
        async with pool.acquire() as conn:
            allowed=await conn.fetchval('''SELECT 1 FROM bot_index_public_sources s JOIN bot_index_bots b
                ON b.bot_id=s.bot_id AND b.verified AND b.health='live'
                WHERE s.bot_id=$1 AND s.chat_id=$2 AND s.sender_id=$3 AND s.chat_username=$4 AND s.sender_username=$5''',
                owner,chat,sender,chat_name,sender_name)
        if not allowed: continue
        try:
            user=await asyncio.wait_for(limited_call('resolveUsername',lambda:client.get_users(alias),username=alias),timeout=60)
            if getattr(user,'is_bot',None) is not True or getattr(user,'id',None)!=target: continue
            await asyncio.wait_for(resolve(client,limited_call,chat,chat_name,sender,sender_name),timeout=60)
            ids=list(dict.fromkeys(task[7] for task in tasks))
            messages=await asyncio.wait_for(limited_call('get_messages',lambda:client.get_messages(chat,ids)),timeout=60)
        except Exception:
            continue
        if not isinstance(messages,(list,tuple)): messages=[messages]
        by_id={getattr(m,'id',None):m for m in messages if m is not None}
        for _,_,start,_,_,_,_,msg,_,_ in tasks:
            message=by_id.get(msg)
            if (message is None or getattr(getattr(message,'chat',None),'id',None)!=chat
                    or getattr(getattr(message,'from_user',None),'id',None)!=sender): continue
            entries=bot_links.extract_message(message,{alias:target})
            match=next((e for e in entries if e['bot_id']==target and e['start']==start
                        and e['title'].strip() and len(e['title'].strip())<=300),None)
            if match: observations.append((alias,start,owner,target,chat,sender,msg,match['title'].strip()))
    async with pool.acquire() as conn:
        async with conn.transaction():
            if observations:
                await conn.executemany('''INSERT INTO bot_source_observation_outbox(alias,start_payload,source_bot_id,target_bot_id,
                    chat_id,sender_id,message_id,title) VALUES($1,$2,$3,$4,$5,$6,$7,$8)
                    ON CONFLICT(alias,start_payload,source_bot_id,chat_id,sender_id,message_id) DO NOTHING''',observations)
            await conn.execute('''INSERT INTO config(key,value) VALUES('bot_source_verify_directory_cursor',$1)
                ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(bot_ids[-1]))
            await conn.execute('''INSERT INTO config(key,value) VALUES($1,$2)
                ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',cursor_key,str(next_after if raw_tasks else 0))
    if observations: await flush(pool,post,limit,uuid)
    return len(observations)


async def worker(pool,client,limited_call,post,limit,log):
    await asyncio.sleep(random.uniform(180,600))
    while True:
        try:
            async with pool.acquire() as conn:
                uuid=await conn.fetchval("SELECT value FROM config WHERE key='instance_uuid'")
                last=await conn.fetchval("SELECT value FROM config WHERE key='bot_source_verify_checked_at'")
                retry=await conn.fetchval("SELECT value FROM config WHERE key='bot_source_verify_retry_after'")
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
            await verify_once(pool,client,limited_call,post,limit,uuid)
            async with pool.acquire() as conn:
                await conn.execute('''INSERT INTO config(key,value) VALUES('bot_source_verify_checked_at',$1)
                    ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time())))
                await conn.execute("DELETE FROM config WHERE key='bot_source_verify_retry_after'")
            await asyncio.sleep(INTERVAL+random.uniform(0,3600))
        except upload_budget.Exhausted:
            await asyncio.sleep(900)
        except Exception as e:
            log.info('[bot-source-verify] deferred: %s',str(e)[:160])
            delay=INTERVAL+random.uniform(0,3600)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''INSERT INTO config(key,value) VALUES('bot_source_verify_retry_after',$1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time()+delay)))
            except Exception: pass
            await asyncio.sleep(delay)
