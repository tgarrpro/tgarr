"""Corroborate only subscribed bots already seen in public source messages."""
import asyncio
import random
import time
import bot_batch_capability
import bot_links
import upload_budget
from bot_resource_verify import budgeted_post

INTERVAL=24*3600
LIMIT=50
SCHEMA='''CREATE TABLE IF NOT EXISTS bot_known_identity_outbox(
 account_id BIGINT NOT NULL,alias TEXT NOT NULL,bot_id BIGINT NOT NULL,title TEXT NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(account_id,alias));'''

async def ensure_schema(conn):await conn.execute(SCHEMA)

async def flush(pool,post,limit,uuid,account):
    async with pool.acquire() as conn:
        rows=await conn.fetch('''SELECT q.alias,q.bot_id,q.title FROM bot_known_identity_outbox q
          JOIN bot_index_bot_aliases a ON a.alias=q.alias AND a.bot_id=q.bot_id
          JOIN bot_index_bots b ON b.bot_id=q.bot_id AND b.verified AND b.health='live'
          JOIN bot_index_subscriptions sub ON sub.bot_id=q.bot_id AND sub.account_id=q.account_id
          JOIN bot_account_dialogs d ON d.bot_id=q.bot_id AND d.account_id=q.account_id
          WHERE q.account_id=$1 AND lower(d.username)=q.alias AND d.title=q.title AND EXISTS(SELECT 1 FROM bot_index_public_sources s
            JOIN bot_index_origins o ON o.bot_id=s.bot_id AND o.chat_id=s.chat_id AND o.sender_id=s.sender_id
            WHERE s.bot_id=q.bot_id AND o.observed_title IS NOT NULL)
          ORDER BY q.created_at LIMIT $2''',account,LIMIT)
    if not rows:return 0
    entries=[{'alias':r['alias'],'bot_id':r['bot_id'],'title':r['title']} for r in rows]
    result=await budgeted_post(pool,post,limit,'/api/v1/bots/identity-observations',{'instance_uuid':uuid,'entries':entries})
    if type(result.get('count')) is not int or result['count']!=len(rows):raise ValueError('invalid identity receipt')
    async with pool.acquire() as conn:
        await conn.executemany('''DELETE FROM bot_known_identity_outbox WHERE account_id=$1 AND alias=$2 AND bot_id=$3 AND title=$4''',
            [(account,r['alias'],r['bot_id'],r['title']) for r in rows])
    return len(rows)

async def run_once(pool,post,limit,uuid,account):
    if type(account) is not int or not 0<account<2**63:raise ValueError('invalid account')
    async with pool.acquire() as conn:
        await ensure_schema(conn)
    if not await bot_batch_capability.has_sources(pool,account):return 0
    if not await bot_batch_capability.available(pool,post,limit,uuid):return 0
    sent=await flush(pool,post,limit,uuid,account)
    async with pool.acquire() as conn:
        after=await conn.fetchval("SELECT value FROM config WHERE key='bot_known_identity_cursor'") or ''
        rows=await conn.fetch('''SELECT a.alias,b.bot_id,d.title FROM bot_index_bot_aliases a
          JOIN bot_index_bots b ON b.bot_id=a.bot_id AND b.verified AND b.health='live'
          JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id AND sub.account_id=$1
          JOIN bot_account_dialogs d ON d.bot_id=b.bot_id AND d.account_id=sub.account_id
          WHERE a.alias>$2 AND lower(d.username)=a.alias AND EXISTS(SELECT 1 FROM bot_index_public_sources s JOIN bot_index_origins o
            ON o.bot_id=s.bot_id AND o.chat_id=s.chat_id AND o.sender_id=s.sender_id
            WHERE s.bot_id=b.bot_id AND o.observed_title IS NOT NULL)
          ORDER BY a.alias LIMIT $3''',account,after,LIMIT)
    if not rows:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM config WHERE key='bot_known_identity_cursor'")
        return sent
    names=[r['alias'] for r in rows if bot_links.safe_title(r['title'])]
    if not names:
        async with pool.acquire() as conn:
            await conn.execute('''INSERT INTO config(key,value) VALUES('bot_known_identity_cursor',$1)
              ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',rows[-1]['alias'])
        return sent
    response=await budgeted_post(pool,post,limit,'/api/v1/bots/sources/identity-tasks',{'instance_uuid':uuid,'aliases':names})
    requested=response.get('aliases')
    if (not isinstance(requested,list) or len(requested)>len(names)
            or any(not isinstance(x,str) or x not in names for x in requested)
            or len(set(requested))!=len(requested)):
        raise ValueError('invalid identity task response')
    chosen=[r for r in rows if r['alias'] in requested]
    async with pool.acquire() as conn,conn.transaction():
        if chosen:
            await conn.executemany('''INSERT INTO bot_known_identity_outbox(account_id,alias,bot_id,title) VALUES($1,$2,$3,$4)
              ON CONFLICT(account_id,alias) DO UPDATE SET bot_id=EXCLUDED.bot_id,title=EXCLUDED.title,created_at=now()''',
              [(account,r['alias'],r['bot_id'],r['title']) for r in chosen])
        await conn.execute('''INSERT INTO config(key,value) VALUES('bot_known_identity_cursor',$1)
          ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',rows[-1]['alias'])
    return sent+await flush(pool,post,limit,uuid,account)

async def worker(pool,post,limit,account,log):
    await asyncio.sleep(random.uniform(180,600))
    while True:
        try:
            async with pool.acquire() as conn:
                uuid=await conn.fetchval("SELECT value FROM config WHERE key='instance_uuid'")
            if uuid:await run_once(pool,post,limit,uuid,account)
        except upload_budget.Exhausted:pass
        except Exception as error:log.info('[bot-known-identity] deferred: %s',type(error).__name__)
        await asyncio.sleep(INTERVAL+random.uniform(0,3600))
