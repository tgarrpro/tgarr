"""Budgeted public-source bootstrap using already indexed local messages.

No Telegram calls, private bot replies or account identifiers are sent.
"""
import asyncio
import random
import time
import hashlib
import bot_batch_capability
import bot_batch_protocol
import bot_bootstrap_verify
import bot_resource_report
import upload_budget
from bot_resource_verify import budgeted_post

LIMIT=20
INTERVAL=24*3600
_MEDIA_RE=(r'(s[0-9]{1,2}[ ._-]*e[0-9]{1,3}|(19|20)[0-9]{2}|\.(mkv|mp4|avi|mov)([^a-z]|$)|'
           r'第[0-9一二三四五六七八九十百零〇两]{1,6}[集话話]|'
           r'[0-9]{1,3}[[:space:]]*('+'\u7535\u89c6\u5267|\u52a8\u6f2b'+r')[[:space:]]*$)')
SCHEMA='''
CREATE TABLE IF NOT EXISTS bot_known_source_sent(
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,chat_id BIGINT NOT NULL,sender_id BIGINT NOT NULL,
 sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(account_id,bot_id,chat_id,sender_id));
CREATE TABLE IF NOT EXISTS bot_known_source_retry(
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,chat_id BIGINT NOT NULL,sender_id BIGINT NOT NULL,
 retry_after TIMESTAMPTZ NOT NULL,PRIMARY KEY(account_id,bot_id,chat_id,sender_id));
CREATE TABLE IF NOT EXISTS bot_known_source_observations(
 account_id BIGINT NOT NULL,candidate_id BIGINT NOT NULL,target_bot_id BIGINT NOT NULL,
 chat_id BIGINT NOT NULL,sender_id BIGINT NOT NULL,message_id BIGINT NOT NULL,
 chat_username TEXT NOT NULL,sender_username TEXT NOT NULL,alias TEXT NOT NULL,start_payload TEXT NOT NULL,title TEXT NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(account_id,candidate_id));
'''

async def ensure_schema(conn):await conn.execute(SCHEMA)

async def report_once(pool,post,limit,uuid,account):
    async with pool.acquire() as conn:
        rows=await conn.fetch('''SELECT DISTINCT ON (s.bot_id,s.chat_id,s.sender_id)
            s.bot_id,s.chat_id,s.chat_username,s.sender_id,s.sender_username,o.message_id,
            a.alias,o.start_payload,o.observed_title AS title
          FROM bot_index_public_sources s
          JOIN bot_index_bots b ON b.bot_id=s.bot_id AND b.verified AND b.health='live'
          JOIN bot_index_subscriptions sub ON sub.bot_id=s.bot_id AND sub.account_id=$1
          JOIN bot_account_dialogs d ON d.bot_id=s.bot_id AND d.account_id=sub.account_id
          JOIN bot_index_bot_aliases a ON a.bot_id=s.bot_id AND a.alias=lower(d.username)
          JOIN bot_index_origins o ON o.bot_id=s.bot_id AND o.chat_id=s.chat_id AND o.sender_id=s.sender_id
          WHERE s.source_scope='local' AND NOT EXISTS(SELECT 1 FROM bot_known_source_sent done
                WHERE done.account_id=$1 AND done.bot_id=s.bot_id AND done.chat_id=s.chat_id AND done.sender_id=s.sender_id)
            AND NOT EXISTS(SELECT 1 FROM bot_known_source_retry retry WHERE retry.account_id=$1 AND retry.bot_id=s.bot_id
                AND retry.chat_id=s.chat_id AND retry.sender_id=s.sender_id AND retry.retry_after>now())
            AND o.observed_title ~* $3
          ORDER BY s.bot_id,s.chat_id,s.sender_id,o.message_id DESC LIMIT $2''',account,LIMIT,_MEDIA_RE)
    clean=[]
    for row in rows:
        try:bot_batch_protocol.canonical([(row['bot_id'],row['start_payload'],row['chat_id'],row['sender_id'],row['message_id'],row['title'])])
        except ValueError:continue
        clean.append(row)
    rows=clean
    if not rows:return 0
    entries=[{'chat_id':r['chat_id'],'chat_username':r['chat_username'],'sender_id':r['sender_id'],
       'sender_username':r['sender_username'],'message_id':r['message_id'],'alias':r['alias'],
       'start':r['start_payload'],'title':r['title']} for r in rows]
    result=await budgeted_post(pool,post,limit,'/api/v1/bots/sources/bootstrap',{'instance_uuid':uuid,'entries':entries})
    flags=bot_resource_report.acknowledgement(result,len(rows))
    async with pool.acquire() as conn,conn.transaction():
        for row,ok in zip(rows,flags):
            if ok:
                await conn.execute('''INSERT INTO bot_known_source_sent(account_id,bot_id,chat_id,sender_id)
                  SELECT $1,$2,$3,$4 WHERE EXISTS(SELECT 1 FROM bot_index_public_sources s
                    JOIN bot_index_subscriptions sub ON sub.bot_id=s.bot_id AND sub.account_id=$1
                    JOIN bot_index_origins o ON o.bot_id=s.bot_id AND o.chat_id=s.chat_id AND o.sender_id=s.sender_id
                    WHERE s.bot_id=$2 AND s.chat_id=$3 AND s.sender_id=$4 AND s.source_scope='local'
                      AND o.message_id=$5 AND o.start_payload=$6 AND o.observed_title=$7)
                  ON CONFLICT DO NOTHING''',account,row['bot_id'],row['chat_id'],row['sender_id'],row['message_id'],row['start_payload'],row['title'])
            else:
                await conn.execute('''INSERT INTO bot_known_source_retry(account_id,bot_id,chat_id,sender_id,retry_after)
                  VALUES($1,$2,$3,$4,now()+interval '24 hours') ON CONFLICT(account_id,bot_id,chat_id,sender_id)
                  DO UPDATE SET retry_after=EXCLUDED.retry_after''',account,row['bot_id'],row['chat_id'],row['sender_id'])
    return sum(flags)

async def flush(pool,post,limit,uuid,account):
    async with pool.acquire() as conn:
        rows=await conn.fetch('''SELECT q.* FROM bot_known_source_observations q
          JOIN bot_index_bot_aliases a ON a.alias=q.alias AND a.bot_id=q.target_bot_id
          JOIN bot_index_bots b ON b.bot_id=q.target_bot_id AND b.verified AND b.health='live'
          JOIN bot_index_subscriptions sub ON sub.account_id=q.account_id AND sub.bot_id=q.target_bot_id
          JOIN bot_account_dialogs d ON d.account_id=q.account_id AND d.bot_id=q.target_bot_id AND lower(d.username)=q.alias
          JOIN bot_index_public_sources s ON s.bot_id=q.target_bot_id AND s.chat_id=q.chat_id AND s.sender_id=q.sender_id
            AND s.chat_username=q.chat_username AND s.sender_username=q.sender_username
          JOIN bot_index_origins o ON o.bot_id=q.target_bot_id AND o.chat_id=q.chat_id AND o.sender_id=q.sender_id
            AND o.message_id=q.message_id AND o.start_payload=q.start_payload AND o.observed_title=q.title
          WHERE q.account_id=$1 ORDER BY q.created_at LIMIT $2''',account,LIMIT)
    if not rows:return 0
    entries=[{'candidate_id':r['candidate_id'],'target_bot_id':r['target_bot_id'],'title':r['title']} for r in rows]
    response=await budgeted_post(pool,post,limit,'/api/v1/bots/sources/bootstrap-observations',{'instance_uuid':uuid,'entries':entries})
    if type(response.get('count')) is not int or response['count']!=len(rows):raise ValueError('invalid source observation receipt')
    async with pool.acquire() as conn:
        await conn.executemany('''DELETE FROM bot_known_source_observations WHERE account_id=$1 AND candidate_id=$2
          AND target_bot_id=$3 AND title=$4''',[(account,r['candidate_id'],r['target_bot_id'],r['title']) for r in rows])
    return len(rows)

async def verify_once(pool,post,limit,uuid,account):
    sent=await flush(pool,post,limit,uuid,account)
    async with pool.acquire() as conn:
        raw=await conn.fetchval("SELECT value FROM config WHERE key='bot_known_source_bots_cursor'") or '0'
        try:bot_cursor=int(raw)
        except (ValueError,TypeError):bot_cursor=0
        if not 0<=bot_cursor<2**63:bot_cursor=0
        bots=await conn.fetch('''SELECT DISTINCT b.bot_id FROM bot_index_bots b
          JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id AND sub.account_id=$1
          JOIN bot_account_dialogs d ON d.bot_id=b.bot_id AND d.account_id=sub.account_id
          JOIN bot_index_public_sources s ON s.bot_id=b.bot_id JOIN bot_index_origins o
            ON o.bot_id=s.bot_id AND o.chat_id=s.chat_id AND o.sender_id=s.sender_id
          WHERE b.verified AND b.health='live' AND b.bot_id>$2 AND o.observed_title IS NOT NULL ORDER BY b.bot_id LIMIT 50''',account,bot_cursor)
        if not bots and bot_cursor:
            bots=await conn.fetch('''SELECT DISTINCT b.bot_id FROM bot_index_bots b
              JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id AND sub.account_id=$1
              JOIN bot_account_dialogs d ON d.bot_id=b.bot_id AND d.account_id=sub.account_id
              JOIN bot_index_public_sources s ON s.bot_id=b.bot_id JOIN bot_index_origins o
                ON o.bot_id=s.bot_id AND o.chat_id=s.chat_id AND o.sender_id=s.sender_id
              WHERE b.verified AND b.health='live' AND o.observed_title IS NOT NULL ORDER BY b.bot_id LIMIT 50''',account)
        if not bots:return sent
        ids=[r['bot_id'] for r in bots]
        cursor_key='bot_known_source_tasks_'+hashlib.sha256(','.join(map(str,ids)).encode()).hexdigest()[:16]
        after=await conn.fetchval('SELECT value FROM config WHERE key=$1',cursor_key) or '0'
    try:after=int(after)
    except (ValueError,TypeError):after=0
    if not 0<=after<2**63:after=0
    response=await budgeted_post(pool,post,limit,'/api/v1/bots/sources/bootstrap-tasks',
      {'instance_uuid':uuid,'bot_ids':ids,'after':after})
    tasks=response.get('tasks')
    if not isinstance(tasks,list) or len(tasks)>LIMIT:raise ValueError('invalid source task response')
    checked=[];cursor=after
    for task in tasks:
        value=bot_bootstrap_verify.validate(task,cursor);cursor=value[0];checked.append(value)
    observations=[]
    async with pool.acquire() as conn:
        for cid,chat,cn,sender,sn,msg,alias,start,target in checked:
            title=await conn.fetchval('''SELECT o.observed_title FROM bot_index_origins o
              JOIN bot_index_public_sources s ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id
              JOIN bot_index_bot_aliases a ON a.bot_id=o.bot_id AND a.alias=$6
              JOIN bot_index_bots b ON b.bot_id=o.bot_id AND b.verified AND b.health='live'
              JOIN bot_index_subscriptions sub ON sub.bot_id=o.bot_id AND sub.account_id=$1
              JOIN bot_account_dialogs d ON d.bot_id=o.bot_id AND d.account_id=sub.account_id AND lower(d.username)=a.alias
              WHERE o.bot_id=$2 AND o.chat_id=$3 AND o.sender_id=$4 AND o.message_id=$5 AND o.start_payload=$7
                AND s.chat_username=$8 AND s.sender_username=$9 AND o.observed_title IS NOT NULL''',
              account,target,chat,sender,msg,alias,start,cn,sn)
            if title:observations.append((account,cid,target,chat,sender,msg,cn,sn,alias,start,title))
        async with conn.transaction():
            if observations:
                await conn.executemany('''INSERT INTO bot_known_source_observations(account_id,candidate_id,target_bot_id,
                  chat_id,sender_id,message_id,chat_username,sender_username,alias,start_payload,title)
                  VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11) ON CONFLICT(account_id,candidate_id)
                  DO UPDATE SET title=EXCLUDED.title,created_at=now()''',observations)
            await conn.execute('''INSERT INTO config(key,value) VALUES($1,$2)
              ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',cursor_key,str(cursor if tasks else 0))
            await conn.execute('''INSERT INTO config(key,value) VALUES('bot_known_source_bots_cursor',$1)
              ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(ids[-1]))
    return sent+await flush(pool,post,limit,uuid,account)

async def worker(pool,post,limit,account,log):
    await asyncio.sleep(random.uniform(180,600))
    while True:
        try:
            async with pool.acquire() as conn:
                await ensure_schema(conn)
                uuid=await conn.fetchval("SELECT value FROM config WHERE key='instance_uuid'")
            if uuid and await bot_batch_capability.has_sources(pool,account) and await bot_batch_capability.available(pool,post,limit,uuid):
                await report_once(pool,post,limit,uuid,account)
                await verify_once(pool,post,limit,uuid,account)
        except upload_budget.Exhausted:pass
        except Exception as error:log.info('[bot-known-source] deferred: %s',type(error).__name__)
        await asyncio.sleep(INTERVAL+random.uniform(0,3600))
