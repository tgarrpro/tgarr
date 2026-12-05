"""Low-frequency capability detection for private center bot indexing."""
import asyncio
import random
import time
import upload_budget
from bot_resource_verify import budgeted_post

INTERVAL=24*3600
_lock=asyncio.Lock()

async def has_sources(pool,account):
    if type(account) is not int or not 0<account<2**63:return False
    async with pool.acquire() as conn:
        return bool(await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM bot_index_subscriptions sub
          JOIN bot_account_dialogs d ON d.account_id=sub.account_id AND d.bot_id=sub.bot_id
          JOIN bot_index_bots b ON b.bot_id=sub.bot_id AND b.verified AND b.health='live'
          JOIN bot_index_public_sources s ON s.bot_id=b.bot_id JOIN bot_index_origins o
            ON o.bot_id=s.bot_id AND o.chat_id=s.chat_id AND o.sender_id=s.sender_id
          WHERE sub.account_id=$1 AND o.observed_title IS NOT NULL)''',account))

async def available(pool,post,limit,uuid):
    async with _lock:
        async with pool.acquire() as conn:
            rows=await conn.fetch("SELECT key,value FROM config WHERE key=ANY($1::text[])",
                ['bot_index_capability_until','bot_index_capability_protocol'])
        values={r['key']:r['value'] for r in rows}
        try:until=int(values.get('bot_index_capability_until') or 0)
        except (ValueError,TypeError):until=0
        now=int(time.time())
        if now<until<=now+INTERVAL+7200:
            return values.get('bot_index_capability_protocol')=='public-message-attestation-v1'
        protocol=''
        try:
            result=await budgeted_post(pool,post,limit,'/api/v1/bots/index-batches/capabilities',{'instance_uuid':uuid})
            if (result.get('protocol')=='public-message-attestation-v1' and result.get('max_groups')==20
                    and result.get('max_entries')==200):protocol=result['protocol']
        except upload_budget.Exhausted:
            raise
        except Exception:
            pass
        until=now+INTERVAL+random.randint(0,3600)
        async with pool.acquire() as conn:
            await conn.executemany('''INSERT INTO config(key,value) VALUES($1,$2)
                ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',
                [('bot_index_capability_until',str(until)),('bot_index_capability_protocol',protocol)])
        return bool(protocol)
