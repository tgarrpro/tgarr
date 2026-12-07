"""Promote locally retained links only after their bot alias is verified."""
import asyncio
import random

BATCH = 500


async def promote(conn, limit=BATCH):
    if type(limit) is not int or not 1 <= limit <= BATCH:
        raise ValueError('invalid promotion batch')
    async with conn.transaction():
        rows = await conn.fetch('''
            SELECT p.alias,p.start_payload,p.title,p.chat_id,p.sender_id,p.message_id,p.posted_at,a.bot_id
            FROM bot_index_pending_links p
            JOIN bot_index_bot_aliases a ON a.alias=p.alias
            JOIN bot_index_bots b ON b.bot_id=a.bot_id
            WHERE b.verified AND b.health='live' AND p.promoted_at IS NULL
            ORDER BY p.observed_at,p.alias,p.start_payload
            LIMIT $1 FOR UPDATE OF p SKIP LOCKED FOR SHARE OF a,b
        ''', limit)
        if not rows:
            return 0
        await conn.executemany('''
            INSERT INTO bot_index_resources(bot_id,start_payload,title) VALUES($1,$2,$3)
            ON CONFLICT(bot_id,start_payload) DO NOTHING
        ''', [(r['bot_id'],r['start_payload'],r['title']) for r in rows])
        await conn.executemany('''
            INSERT INTO bot_index_origins(bot_id,start_payload,chat_id,sender_id,message_id,posted_at,observed_title)
            VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT(bot_id,start_payload,chat_id,sender_id,message_id)
            DO UPDATE SET posted_at=COALESCE(bot_index_origins.posted_at,EXCLUDED.posted_at),
              central_reported_at=CASE WHEN bot_index_origins.observed_title IS DISTINCT FROM EXCLUDED.observed_title THEN NULL ELSE bot_index_origins.central_reported_at END,
              central_retry_after=CASE WHEN bot_index_origins.observed_title IS DISTINCT FROM EXCLUDED.observed_title THEN NULL ELSE bot_index_origins.central_retry_after END,
              observed_title=EXCLUDED.observed_title
        ''', [(r['bot_id'],r['start_payload'],r['chat_id'],r['sender_id'],r['message_id'],r.get('posted_at'),r['title']) for r in rows])
        await conn.executemany('''
            UPDATE bot_index_pending_links SET promoted_at=now()
            WHERE alias=$1 AND start_payload=$2 AND chat_id=$3 AND sender_id=$4 AND message_id=$5
        ''', [(r['alias'],r['start_payload'],r['chat_id'],r['sender_id'],r['message_id']) for r in rows])
        await conn.executemany('''
            DELETE FROM bot_index_pending_links WHERE alias=$1 AND start_payload=$2 AND chat_id=$3
              AND sender_id=$4 AND message_id=$5 AND central_reported_at IS NOT NULL
        ''', [(r['alias'],r['start_payload'],r['chat_id'],r['sender_id'],r['message_id']) for r in rows])
    return len(rows)


KEEP = '90 days'


async def worker(pool, log):
    await asyncio.sleep(random.uniform(30, 90))
    while True:
        try:
            async with pool.acquire() as conn:
                n = await promote(conn)
                if n != BATCH:
                    # A link to a bot this account does not have waits for that bot to become known.
                    # It does not wait for ever: nothing else ever took these rows away.
                    await conn.execute(f"DELETE FROM bot_index_pending_links WHERE promoted_at IS NULL "
                                       f"AND central_reported_at IS NULL AND observed_at<now()-interval '{KEEP}'")
                    await conn.execute(f"DELETE FROM bot_bootstrap_hints WHERE central_reported_at IS NULL "
                                       f"AND observed_at<now()-interval '{KEEP}'")
            await asyncio.sleep(1 if n == BATCH else 300)
        except Exception as e:
            log.warning('[bot-index] pending promotion deferred: %s', str(e)[:160])
            await asyncio.sleep(600)
