"""Client-local public bot catalog and per-account choices.

Starting a Telegram bot is intentionally not part of subscribing here.
"""
from fastapi import HTTPException
import bot_direct_local

SCHEMA = '''
CREATE TABLE IF NOT EXISTS bot_account_dialogs (
    account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,username TEXT,title TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(account_id,bot_id)
);
CREATE TABLE IF NOT EXISTS bot_index_bots (
    bot_id BIGINT PRIMARY KEY CHECK (bot_id > 0),
    username TEXT NOT NULL,
    title TEXT NOT NULL,
    verified BOOLEAN NOT NULL DEFAULT false,
    health TEXT NOT NULL DEFAULT 'unknown' CHECK (health IN ('unknown','live','dead')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE bot_index_bots ADD COLUMN IF NOT EXISTS directory_version BIGINT NOT NULL DEFAULT 0;
ALTER TABLE bot_index_bots ADD COLUMN IF NOT EXISTS health_generation BIGINT NOT NULL DEFAULT -1;
ALTER TABLE bot_index_bots ADD COLUMN IF NOT EXISTS audience TEXT NOT NULL DEFAULT 'sfw';
ALTER TABLE bot_index_bots ADD COLUMN IF NOT EXISTS verification_scope TEXT NOT NULL DEFAULT 'central';
CREATE TABLE IF NOT EXISTS bot_index_unsubscribed (
    account_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY(account_id,bot_id)
);
CREATE TABLE IF NOT EXISTS bot_index_bot_aliases (
    alias TEXT PRIMARY KEY,bot_id BIGINT NOT NULL REFERENCES bot_index_bots(bot_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS bot_index_resources (
    bot_id BIGINT NOT NULL CHECK (bot_id > 0),start_payload TEXT NOT NULL,title TEXT NOT NULL,
    health TEXT NOT NULL DEFAULT 'unknown' CHECK (health IN ('unknown','live','dead')),
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY (bot_id,start_payload)
);
CREATE TABLE IF NOT EXISTS bot_index_public_sources (
    bot_id BIGINT NOT NULL REFERENCES bot_index_bots(bot_id) ON DELETE CASCADE,
    chat_id BIGINT NOT NULL CHECK(chat_id<0),chat_username TEXT NOT NULL,
    sender_id BIGINT NOT NULL CHECK(sender_id>0),sender_username TEXT NOT NULL,
    PRIMARY KEY(bot_id,chat_id,sender_id)
);
ALTER TABLE bot_index_public_sources ADD COLUMN IF NOT EXISTS source_generation BIGINT NOT NULL DEFAULT -1;
ALTER TABLE bot_index_public_sources ADD COLUMN IF NOT EXISTS source_scope TEXT NOT NULL DEFAULT 'central';
CREATE TABLE IF NOT EXISTS bot_index_origins (
    bot_id BIGINT NOT NULL,start_payload TEXT NOT NULL,chat_id BIGINT NOT NULL,sender_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL CHECK(message_id>0),observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(bot_id,start_payload,chat_id,sender_id,message_id),
    FOREIGN KEY(bot_id,start_payload) REFERENCES bot_index_resources(bot_id,start_payload) ON DELETE CASCADE
);
ALTER TABLE bot_index_origins ADD COLUMN IF NOT EXISTS posted_at TIMESTAMPTZ;
ALTER TABLE bot_index_origins ADD COLUMN IF NOT EXISTS observed_title TEXT;
CREATE TABLE IF NOT EXISTS bot_index_subscriptions (
    account_id BIGINT NOT NULL CHECK (account_id > 0),
    bot_id BIGINT NOT NULL REFERENCES bot_index_bots(bot_id) ON DELETE CASCADE,
    subscribed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(account_id,bot_id)
);
ALTER TABLE bot_index_subscriptions ADD COLUMN IF NOT EXISTS dialog_managed BOOLEAN NOT NULL DEFAULT false;
'''


async def ensure_schema(conn):
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',825013746630)
        await conn.execute(SCHEMA)


async def list_dialogs(pool, account_id, q=None, adult_enabled=False, adult_regex='a^'):
    if not account_id:
        return []
    words = (q or '').lower().split()[:10]
    async with pool.acquire() as conn:
        return await conn.fetch(f'''SELECT d.bot_id,d.username,d.title,COALESCE(stats.films,0) AS films,
                   COALESCE(stats.files,0) AS files,COALESCE(latest.links,0)+COALESCE(private_links.links,0) AS links,
                   latest.last_post FROM bot_account_dialogs d
            LEFT JOIN LATERAL (
                SELECT count(*) FILTER(WHERE r.release_category IN ('movie','tv')) AS films,count(*) AS files
                FROM bot_media_requests r JOIN bot_index_bots b ON b.bot_id=r.bot_id AND b.verified AND b.health='live'
                  AND b.health_generation=r.verified_bot_generation
                JOIN bot_index_subscriptions sub ON sub.bot_id=r.bot_id AND sub.account_id=r.account_id
                WHERE r.account_id=d.account_id AND r.bot_id=d.bot_id AND r.state='ready'
                  AND r.file_unique_id IS NOT NULL AND r.media_verified_at>now()-interval '45 days'
                  AND ($3 OR NOT (b.audience='nsfw' OR r.source_audience='nsfw' OR r.source_title ~* $4
                        OR COALESCE(r.file_name,'') ~* $4 OR b.username ~* $4 OR b.title ~* $4))
                  AND (EXISTS(SELECT 1 FROM bot_index_resources x JOIN bot_index_origins o
                    ON o.bot_id=x.bot_id AND o.start_payload=x.start_payload JOIN bot_index_public_sources s
                    ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id
                    WHERE x.bot_id=r.bot_id AND x.start_payload=r.start_payload AND x.health<>'dead'
                      AND o.chat_id=r.verified_chat_id AND o.sender_id=r.verified_sender_id
                      AND o.message_id=r.verified_message_id AND s.source_generation=r.verified_source_generation)
                      OR {bot_direct_local.eligible_sql('r')})
            ) stats ON true
            LEFT JOIN LATERAL (
                SELECT max(o.posted_at) AS last_post,count(DISTINCT o.start_payload) AS links FROM bot_index_origins o
                JOIN bot_index_resources x ON x.bot_id=o.bot_id AND x.start_payload=o.start_payload AND x.health<>'dead'
                JOIN bot_index_public_sources s ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id
                JOIN bot_index_bots b ON b.bot_id=o.bot_id AND b.verified AND b.health='live'
                WHERE o.bot_id=d.bot_id AND ($3 OR NOT (b.audience='nsfw' OR x.title ~* $4
                  OR b.username ~* $4 OR b.title ~* $4))
            ) latest ON true
            LEFT JOIN LATERAL (
                SELECT count(*) AS links FROM bot_direct_candidates dc
                JOIN bot_direct_permissions dp ON dp.account_id=dc.account_id AND dp.bot_id=dc.bot_id
                  AND dp.enabled AND dp.adapter='sotv-v1'
                JOIN bot_index_subscriptions sub ON sub.account_id=dc.account_id AND sub.bot_id=dc.bot_id
                JOIN bot_index_bots b ON b.bot_id=dc.bot_id AND b.verified AND b.health='live'
                WHERE dc.account_id=d.account_id AND dc.bot_id=d.bot_id
                  AND NOT EXISTS(SELECT 1 FROM bot_index_resources dead
                    WHERE dead.bot_id=dc.bot_id AND dead.start_payload=dc.start_payload AND dead.health='dead')
                  AND ($3 OR NOT (b.audience='nsfw' OR dc.title ~* $4 OR b.username ~* $4 OR b.title ~* $4))
                  AND NOT EXISTS(SELECT 1 FROM bot_index_resources x JOIN bot_index_origins o
                    ON o.bot_id=x.bot_id AND o.start_payload=x.start_payload JOIN bot_index_public_sources s
                    ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id
                    WHERE x.bot_id=dc.bot_id AND x.start_payload=dc.start_payload AND x.health<>'dead')
            ) private_links ON true
            WHERE d.account_id=$1 AND ($3 OR NOT (COALESCE(d.username,'') ~* $4 OR d.title ~* $4))
              AND NOT EXISTS (SELECT 1 FROM unnest($2::text[]) w
                WHERE position(w IN lower(d.title || ' ' || COALESCE(d.username,'')))=0)
            ORDER BY lower(d.title),d.bot_id LIMIT 500''',account_id,words,adult_enabled,adult_regex)


async def list_bots(pool, account_id, limit=51, offset=0, q=None, audience='sfw', adult_regex='a^'):
    words = (q or '').lower().split()[:10]
    if audience not in ('sfw','nsfw','any'): audience='sfw'
    async with pool.acquire() as conn:
        return await conn.fetch('''
            SELECT b.bot_id,b.username,b.title,(s.bot_id IS NOT NULL) AS subscribed
            FROM bot_index_bots b LEFT JOIN bot_index_subscriptions s
              ON s.bot_id=b.bot_id AND s.account_id=$1
            WHERE b.verified AND b.health <> 'dead'
              AND ($5='any' OR ($5='nsfw' AND (b.audience='nsfw' OR b.username ~* $6 OR b.title ~* $6
                    OR EXISTS(SELECT 1 FROM bot_index_resources br WHERE br.bot_id=b.bot_id AND br.health<>'dead' AND br.title ~* $6)))
                   OR ($5='sfw' AND NOT (b.audience='nsfw' OR b.username ~* $6 OR b.title ~* $6
                    OR EXISTS(SELECT 1 FROM bot_index_resources br WHERE br.bot_id=b.bot_id AND br.health<>'dead' AND br.title ~* $6))))
              AND NOT EXISTS (SELECT 1 FROM unnest($2::text[]) w
                  WHERE position(w IN lower(b.title || ' ' || b.username)) = 0)
            ORDER BY lower(b.title),b.bot_id LIMIT $3 OFFSET $4
        ''', account_id or 0, words, max(1, min(int(limit), 100)), max(0, min(int(offset), 1000000)),audience,adult_regex)


def mount(app, get_pool, get_account, get_adult_enabled=None, adult_regex='a^'):
    @app.post('/api/bots/{bot_id}/subscribe')
    async def subscribe_bot(bot_id: int):
        account = get_account()
        if type(account) is not int or account <= 0:
            raise HTTPException(401, 'sign in')
        if bot_id <= 0 or bot_id >= 2**63:
            raise HTTPException(404, 'not found')
        adult_enabled = await get_adult_enabled() if get_adult_enabled else False
        async with get_pool().acquire() as conn:
            result = await conn.fetchval('''
                INSERT INTO bot_index_subscriptions(account_id,bot_id)
                SELECT $1,b.bot_id FROM bot_index_bots b
                WHERE b.bot_id=$2 AND b.verified AND b.health <> 'dead'
                  AND ($3 OR NOT (b.audience='nsfw' OR b.username ~* $4 OR b.title ~* $4
                    OR EXISTS(SELECT 1 FROM bot_index_resources br WHERE br.bot_id=b.bot_id AND br.health<>'dead' AND br.title ~* $4)))
                ON CONFLICT(account_id,bot_id) DO UPDATE SET dialog_managed=false
                RETURNING bot_id
            ''', account, bot_id, adult_enabled, adult_regex)
        if not result:
            raise HTTPException(404, 'not found')
        async with get_pool().acquire() as conn:
            await conn.execute('DELETE FROM bot_index_unsubscribed WHERE account_id=$1 AND bot_id=$2', account, bot_id)
        return {'status': 'ok'}

    @app.post('/api/bots/{bot_id}/unsubscribe')
    async def unsubscribe_bot(bot_id: int):
        account = get_account()
        if type(account) is not int or account <= 0:
            raise HTTPException(401, 'sign in')
        if bot_id <= 0 or bot_id >= 2**63:
            raise HTTPException(404, 'not found')
        async with get_pool().acquire() as conn:
            # remembered: a bot that is still in the account's Telegram chats is not followed
            # again by the next look at the chat list
            await conn.execute('''WITH gone AS (DELETE FROM bot_index_subscriptions WHERE account_id=$1 AND bot_id=$2)
                INSERT INTO bot_index_unsubscribed(account_id,bot_id) VALUES($1,$2) ON CONFLICT DO NOTHING''', account, bot_id)
        return {'status': 'ok'}
