"""Schedule one bounded source-history rebuild for missing legacy titles.

This never asks a bot for a file. The existing subscribed-source scanner owns
Telegram access, idle scheduling, rate limits, checkpoints and FloodWait.
"""
SCHEMA='''
CREATE TABLE IF NOT EXISTS bot_origin_title_rescans(
 account_id BIGINT NOT NULL,chat_id BIGINT NOT NULL,sender_id BIGINT NOT NULL,
 scheduled_at TIMESTAMPTZ NOT NULL DEFAULT now(),had_missing BOOLEAN NOT NULL,
 PRIMARY KEY(account_id,chat_id,sender_id));
'''


async def ensure_schema(conn):
    await conn.execute(SCHEMA)


async def prepare(conn,account,bot,chat,sender):
    """Reset one completed watermark once, never interrupt an active job."""
    async with conn.transaction():
        complete=await conn.fetchval("SELECT value='1' FROM config WHERE key='bot_origin_title_backfill_completed'")
        if not complete:return False
        subscribed=await conn.fetchval('''SELECT 1 FROM bot_index_subscriptions sub
          JOIN bot_account_dialogs d ON d.account_id=sub.account_id AND d.bot_id=sub.bot_id
          JOIN bot_index_public_sources s ON s.bot_id=sub.bot_id AND s.chat_id=$3 AND s.sender_id=$4
          JOIN bot_index_bots b ON b.bot_id=sub.bot_id AND b.verified AND b.health='live'
          WHERE sub.account_id=$1 AND sub.bot_id=$2 FOR SHARE OF sub,d,s,b''',account,bot,chat,sender)
        if not subscribed:return False
        job=await conn.fetchrow('''SELECT status FROM bot_index_jobs WHERE account_id=$1 AND chat_id=$2 AND sender_id=$3
          FOR UPDATE''',account,chat,sender)
        if job and job['status']!='complete':return False
        watermark=await conn.fetchval('''SELECT upper_id FROM bot_index_scan_watermarks
          WHERE account_id=$1 AND chat_id=$2 AND sender_id=$3 FOR UPDATE''',account,chat,sender)
        if watermark is None:return False
        missing=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM bot_index_origins o
          JOIN bot_index_subscriptions sub ON sub.bot_id=o.bot_id AND sub.account_id=$1
          JOIN bot_account_dialogs d ON d.account_id=sub.account_id AND d.bot_id=sub.bot_id
          JOIN bot_index_bots b ON b.bot_id=o.bot_id AND b.verified AND b.health='live'
          JOIN bot_index_resources r ON r.bot_id=o.bot_id AND r.start_payload=o.start_payload AND r.health<>'dead'
          WHERE o.chat_id=$2 AND o.sender_id=$3 AND o.observed_title IS NULL LIMIT 1)''',account,chat,sender)
        marked=await conn.fetchval('''INSERT INTO bot_origin_title_rescans(account_id,chat_id,sender_id,had_missing)
          VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING RETURNING 1''',account,chat,sender,missing)
        if not marked or not missing:return False
        await conn.execute('''DELETE FROM bot_index_jobs WHERE account_id=$1 AND chat_id=$2 AND sender_id=$3 AND status='complete' ''',account,chat,sender)
        await conn.execute('''DELETE FROM bot_index_scan_watermarks WHERE account_id=$1 AND chat_id=$2 AND sender_id=$3''',account,chat,sender)
        return True
