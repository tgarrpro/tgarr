"""Client-local, transactional storage for bot resource indexing.

This module never contacts Telegram or the central registry. Public bot links
and source evidence are distinct from private account-specific media replies.
"""
import re
from datetime import datetime, timezone
import bot_links
from bot_scan import Snapshot, advance, next_window, WINDOW_CAP

_START = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_ALIAS = re.compile(r'^[a-z][a-z0-9_]{0,31}$')
MAX_PAGE_MESSAGES = 1000
MAX_PAGE_ENTRIES = 10000
MAX_PENDING_CANDIDATES = 100000
MAX_PENDING_LINKS = 1000000
_CANDIDATE_LOCK = 825013746623
_BOOTSTRAP_LOCK = 825013746630


class CandidateQueueFull(Exception):
    """The caller must retry the page; its checkpoint was not advanced."""

SCHEMA = '''
CREATE TABLE IF NOT EXISTS bot_account_dialogs (
    account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,username TEXT,title TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(account_id,bot_id)
);
CREATE TABLE IF NOT EXISTS bot_local_alias_checks (
    account_id BIGINT NOT NULL,alias TEXT NOT NULL,retry_after TIMESTAMPTZ NOT NULL,
    PRIMARY KEY(account_id,alias)
);
CREATE TABLE IF NOT EXISTS bot_candidate_queue (
    alias TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','reported')),
    discovered_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    reported_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS bot_candidate_queue_pending ON bot_candidate_queue(alias) WHERE state='pending';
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
    alias TEXT PRIMARY KEY,
    bot_id BIGINT NOT NULL REFERENCES bot_index_bots(bot_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS bot_index_public_sources (
    bot_id BIGINT NOT NULL REFERENCES bot_index_bots(bot_id) ON DELETE CASCADE,
    chat_id BIGINT NOT NULL CHECK (chat_id < 0),
    chat_username TEXT NOT NULL,
    sender_id BIGINT NOT NULL CHECK (sender_id > 0),
    sender_username TEXT NOT NULL,
    PRIMARY KEY(bot_id,chat_id,sender_id)
);
ALTER TABLE bot_index_public_sources ADD COLUMN IF NOT EXISTS source_generation BIGINT NOT NULL DEFAULT -1;
ALTER TABLE bot_index_public_sources ADD COLUMN IF NOT EXISTS source_scope TEXT NOT NULL DEFAULT 'central';
CREATE TABLE IF NOT EXISTS bot_index_subscriptions (
    account_id BIGINT NOT NULL CHECK (account_id > 0),
    bot_id BIGINT NOT NULL REFERENCES bot_index_bots(bot_id) ON DELETE CASCADE,
    subscribed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(account_id,bot_id)
);
ALTER TABLE bot_index_subscriptions ADD COLUMN IF NOT EXISTS dialog_managed BOOLEAN NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS bot_index_jobs (
    account_id BIGINT NOT NULL CHECK (account_id > 0),
    chat_id BIGINT NOT NULL,
    sender_id BIGINT NOT NULL CHECK (sender_id > 0),
    upper_id BIGINT NOT NULL CHECK (upper_id > 0),
    before_id BIGINT NOT NULL CHECK (before_id > 0),
    seen BIGINT NOT NULL DEFAULT 0 CHECK (seen >= 0),
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'partial', 'complete')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, chat_id, sender_id)
);
ALTER TABLE bot_index_jobs ADD COLUMN IF NOT EXISTS window_max_date INTEGER NOT NULL DEFAULT 0;
ALTER TABLE bot_index_jobs ADD COLUMN IF NOT EXISTS window_seen BIGINT NOT NULL DEFAULT 0;
ALTER TABLE bot_index_jobs ADD COLUMN IF NOT EXISTS boundary_second INTEGER NOT NULL DEFAULT 0;
ALTER TABLE bot_index_jobs ADD COLUMN IF NOT EXISTS initial_count BIGINT;
ALTER TABLE bot_index_jobs ADD COLUMN IF NOT EXISTS incremental_floor BIGINT NOT NULL DEFAULT 0;
ALTER TABLE bot_index_jobs ADD COLUMN IF NOT EXISTS partial_retries INTEGER NOT NULL DEFAULT 0;
ALTER TABLE bot_index_jobs ADD COLUMN IF NOT EXISTS partial_retry_after TIMESTAMPTZ;
CREATE TABLE IF NOT EXISTS bot_index_scan_watermarks (
    account_id BIGINT NOT NULL,chat_id BIGINT NOT NULL,sender_id BIGINT NOT NULL,
    upper_id BIGINT NOT NULL CHECK(upper_id>0),updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(account_id,chat_id,sender_id)
);
CREATE TABLE IF NOT EXISTS bot_index_scan_schedule (
    account_id BIGINT NOT NULL,chat_id BIGINT NOT NULL,sender_id BIGINT NOT NULL,
    next_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(account_id,chat_id,sender_id)
);
CREATE TABLE IF NOT EXISTS bot_index_resources (
    bot_id BIGINT NOT NULL CHECK (bot_id > 0),
    start_payload TEXT NOT NULL,
    title TEXT NOT NULL,
    health TEXT NOT NULL DEFAULT 'unknown' CHECK (health IN ('unknown','live','dead')),
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (bot_id, start_payload)
);
CREATE TABLE IF NOT EXISTS bot_index_origins (
    bot_id BIGINT NOT NULL,
    start_payload TEXT NOT NULL,
    chat_id BIGINT NOT NULL,
    sender_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL CHECK (message_id > 0),
    observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (bot_id, start_payload, chat_id, sender_id, message_id),
    FOREIGN KEY (bot_id, start_payload) REFERENCES bot_index_resources(bot_id,start_payload) ON DELETE CASCADE
);
ALTER TABLE bot_index_origins ADD COLUMN IF NOT EXISTS central_reported_at TIMESTAMPTZ;
ALTER TABLE bot_index_origins ADD COLUMN IF NOT EXISTS central_retry_after TIMESTAMPTZ;
ALTER TABLE bot_index_origins ADD COLUMN IF NOT EXISTS posted_at TIMESTAMPTZ;
ALTER TABLE bot_index_origins ADD COLUMN IF NOT EXISTS observed_title TEXT;
ALTER TABLE bot_index_origins ADD COLUMN IF NOT EXISTS date_retry_after TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS bot_index_origins_unreported ON bot_index_origins(observed_at) WHERE central_reported_at IS NULL;
CREATE TABLE IF NOT EXISTS bot_index_pending_links (
    alias TEXT NOT NULL,
    start_payload TEXT NOT NULL,
    title TEXT NOT NULL,
    chat_id BIGINT NOT NULL,
    sender_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(alias,start_payload,chat_id,sender_id,message_id)
);
ALTER TABLE bot_index_pending_links ADD COLUMN IF NOT EXISTS promoted_at TIMESTAMPTZ;
ALTER TABLE bot_index_pending_links ADD COLUMN IF NOT EXISTS central_reported_at TIMESTAMPTZ;
ALTER TABLE bot_index_pending_links ADD COLUMN IF NOT EXISTS central_retry_after TIMESTAMPTZ;
ALTER TABLE bot_index_pending_links ADD COLUMN IF NOT EXISTS posted_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS bot_index_pending_unreported ON bot_index_pending_links(observed_at) WHERE central_reported_at IS NULL;
CREATE TABLE IF NOT EXISTS bot_bootstrap_hints (
    chat_id BIGINT NOT NULL, chat_username TEXT NOT NULL, sender_id BIGINT NOT NULL,
    sender_username TEXT NOT NULL, message_id BIGINT NOT NULL, alias TEXT NOT NULL,
    start_payload TEXT NOT NULL, title TEXT NOT NULL, observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(chat_id,sender_id,message_id,alias,start_payload)
);
ALTER TABLE bot_bootstrap_hints ADD COLUMN IF NOT EXISTS central_reported_at TIMESTAMPTZ;
ALTER TABLE bot_bootstrap_hints ADD COLUMN IF NOT EXISTS central_retry_after TIMESTAMPTZ;
ALTER TABLE bot_bootstrap_hints ADD COLUMN IF NOT EXISTS posted_at TIMESTAMPTZ;
CREATE TABLE IF NOT EXISTS bot_bootstrap_observation_outbox (
    candidate_id BIGINT NOT NULL,target_bot_id BIGINT NOT NULL,title TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(candidate_id,target_bot_id)
);
CREATE TABLE IF NOT EXISTS bot_resource_observation_outbox (
    bot_id BIGINT NOT NULL,
    start_payload TEXT NOT NULL,
    chat_id BIGINT NOT NULL,
    sender_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL,
    title TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(bot_id,start_payload,chat_id,sender_id,message_id)
);
ALTER TABLE bot_resource_observation_outbox ADD COLUMN IF NOT EXISTS message_digest TEXT;
CREATE TABLE IF NOT EXISTS bot_identity_observation_outbox (
    alias TEXT PRIMARY KEY,
    bot_id BIGINT NOT NULL,
    title TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS bot_source_observation_outbox (
    alias TEXT NOT NULL,start_payload TEXT NOT NULL,source_bot_id BIGINT NOT NULL,target_bot_id BIGINT NOT NULL,
    chat_id BIGINT NOT NULL,sender_id BIGINT NOT NULL,message_id BIGINT NOT NULL,title TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(alias,start_payload,source_bot_id,chat_id,sender_id,message_id)
);
CREATE TABLE IF NOT EXISTS bot_resource_health_outbox (
    location_id BIGINT NOT NULL,health_version BIGINT NOT NULL,verdict TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(location_id,health_version)
);
ALTER TABLE bot_resource_health_outbox ADD COLUMN IF NOT EXISTS message_digest TEXT;
CREATE TABLE IF NOT EXISTS bot_group_health_outbox (
    group_id BIGINT NOT NULL,health_version BIGINT NOT NULL,message_digest TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(group_id,health_version)
);
CREATE TABLE IF NOT EXISTS bot_identity_health_outbox (
    bot_id BIGINT NOT NULL,health_version BIGINT NOT NULL,verdict TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(bot_id,health_version)
);
'''


async def ensure_schema(conn):
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',825013746630)
        await conn.execute(SCHEMA)


async def discover_names(conn, names, include_verified=False):
    """Queue bounded unverified public names; existing verified aliases are skipped."""
    clean=sorted({name for name in names if isinstance(name,str) and _ALIAS.fullmatch(name)})[:50]
    if not clean:
        return 0
    # Avoid serializing and counting the whole pending queue for names that are
    # already known. The INSERT below repeats these checks under the lock.
    rows=await conn.fetch('''SELECT n FROM unnest($1::text[]) n
        WHERE ($2::boolean OR NOT EXISTS(SELECT 1 FROM bot_index_bot_aliases a WHERE a.alias=n))
          AND NOT EXISTS(SELECT 1 FROM bot_candidate_queue q WHERE q.alias=n)''',clean,include_verified)
    clean=[row['n'] for row in rows]
    if not clean:
        return 0
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',_CANDIDATE_LOCK)
        pending=await conn.fetchval("SELECT count(*) FROM bot_candidate_queue WHERE state='pending'")
        available=max(0,MAX_PENDING_CANDIDATES-pending)
        if not available: return 0
        rows=await conn.fetch('''INSERT INTO bot_candidate_queue(alias)
            SELECT n FROM unnest($1::text[]) n
            WHERE ($3::boolean OR NOT EXISTS(SELECT 1 FROM bot_index_bot_aliases a WHERE a.alias=n))
              AND NOT EXISTS(SELECT 1 FROM bot_candidate_queue q WHERE q.alias=n)
            ORDER BY n LIMIT $2 ON CONFLICT DO NOTHING RETURNING alias''',clean,available,include_verified)
        return len(rows)


async def remember_public_hints(conn, chat_id, chat_username, sender_id, sender_username, message_id, entries,posted_at=None):
    """Retain bounded public-message evidence locally; no hint is trusted or sent here."""
    if (type(chat_id) is not int or not -(2**63)<chat_id<0 or type(sender_id) is not int or not 0<sender_id<2**63
            or type(message_id) is not int or not 0<message_id<2**31
            or not isinstance(chat_username,str) or not _ALIAS.fullmatch(chat_username)
            or not isinstance(sender_username,str) or not _ALIAS.fullmatch(sender_username)):
        return 0
    clean={}
    for item in entries[:50]:
        alias,start,title=item.get('alias'),item.get('start'),item.get('title')
        if (isinstance(alias,str) and _ALIAS.fullmatch(alias) and isinstance(start,str)
                and _START.fullmatch(start) and bot_links.safe_title(title)):
            clean[(alias,start)]=title.strip()
    if not clean: return 0
    if not isinstance(posted_at,datetime): posted_at=None
    elif posted_at.tzinfo is None: posted_at=posted_at.replace(tzinfo=timezone.utc)
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',_BOOTSTRAP_LOCK)
        count=await conn.fetchval('SELECT count(*) FROM bot_bootstrap_hints')
        room=max(0,MAX_PENDING_CANDIDATES-count)
        if not room: return 0
        rows=await conn.fetch('''INSERT INTO bot_bootstrap_hints(chat_id,chat_username,sender_id,sender_username,
                 message_id,alias,start_payload,title,posted_at)
            SELECT $1,$2,$3,$4,$5,e.alias,e.payload,e.title,$10 FROM unnest($6::text[],$7::text[],$8::text[])
                 AS e(alias,payload,title)
            WHERE NOT EXISTS(SELECT 1 FROM bot_bootstrap_hints h WHERE h.chat_id=$1 AND h.sender_id=$3
                AND h.message_id=$5 AND h.alias=e.alias AND h.start_payload=e.payload)
            ORDER BY e.alias,e.payload LIMIT $9 ON CONFLICT DO NOTHING RETURNING 1''',
            chat_id,chat_username,sender_id,sender_username,message_id,
            [k[0] for k in clean],[k[1] for k in clean],list(clean.values()),room,posted_at)
        return len(rows)


def _positive_id(value):
    return type(value) is int and 0 < value < 2**63


async def list_bots(conn, account_id, limit=100, offset=0):
    """Available verified bots and this account's own subscription flags."""
    if not _positive_id(account_id) or type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError('invalid list request')
    return await conn.fetch('''
        SELECT b.bot_id,b.username,b.title,(s.bot_id IS NOT NULL) AS subscribed
        FROM bot_index_bots b LEFT JOIN bot_index_subscriptions s
          ON s.bot_id=b.bot_id AND s.account_id=$1
        WHERE b.verified AND b.health <> 'dead'
        ORDER BY lower(b.title),b.bot_id LIMIT $2 OFFSET $3
    ''', account_id, limit, offset)


async def subscribe(conn, account_id, bot_id):
    """Record a local choice only; never start a bot or join a channel."""
    if not _positive_id(account_id) or not _positive_id(bot_id):
        raise ValueError('invalid subscription')
    return bool(await conn.fetchval('''
        INSERT INTO bot_index_subscriptions(account_id,bot_id)
        SELECT $1,b.bot_id FROM bot_index_bots b
        WHERE b.bot_id=$2 AND b.verified AND b.health <> 'dead'
        ON CONFLICT(account_id,bot_id) DO UPDATE SET account_id=EXCLUDED.account_id
        RETURNING bot_id
    ''', account_id, bot_id))


async def unsubscribe(conn, account_id, bot_id):
    if not _positive_id(account_id) or not _positive_id(bot_id):
        raise ValueError('invalid subscription')
    return bool(await conn.fetchval('''
        DELETE FROM bot_index_subscriptions WHERE account_id=$1 AND bot_id=$2 RETURNING bot_id
    ''', account_id, bot_id))


async def start_snapshot(conn, account_id, chat_id, sender_id, upper_id, reported_count=None, incremental_floor=0):
    if (any(type(x) is not int for x in (account_id, chat_id, sender_id, upper_id))
            or min(account_id, sender_id, upper_id) <= 0 or not chat_id or upper_id >= 2**63 - 1):
        raise ValueError('invalid snapshot identity')
    if reported_count is not None and (type(reported_count) is not int or not 0 <= reported_count < 2**63):
        raise ValueError('invalid reported snapshot count')
    if type(incremental_floor) is not int or not 0<=incremental_floor<upper_id:
        raise ValueError('invalid incremental floor')
    # Existing progress must never be silently reset.
    return await conn.fetchrow('''
        INSERT INTO bot_index_jobs(account_id,chat_id,sender_id,upper_id,before_id,initial_count,incremental_floor)
        VALUES ($1,$2,$3,$4::bigint,$4::bigint+1,$5,$6) ON CONFLICT DO NOTHING RETURNING *
    ''', account_id, chat_id, sender_id, upper_id, reported_count,incremental_floor)


async def save_page(conn, account_id, chat_id, sender_id, expected_before, message_ids, entries, exhausted=False, candidates=(), window=None, pending_entries=()):
    """Atomically persist one source page and advance its checkpoint.

    Each entry must already have a verified destination bot ID and a message_id
    in this page. Empty pages require explicit proof of source exhaustion.
    A stale concurrent worker is rejected before writing any results.
    """
    if type(exhausted) is not bool or len(message_ids) > MAX_PAGE_MESSAGES or len(entries) > MAX_PAGE_ENTRIES:
        raise ValueError('invalid page')
    if len(candidates) > MAX_PAGE_ENTRIES or len(pending_entries) > MAX_PAGE_ENTRIES:
        raise ValueError('too many candidates')
    names = set()
    for name in candidates:
        if not isinstance(name, str) or not _ALIAS.fullmatch(name):
            raise ValueError('invalid candidate')
        names.add(name)
    mids = set(message_ids)
    def posted(value):
        if not isinstance(value,datetime): return None
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    pending_valid = []
    for e in pending_entries:
        if not isinstance(e, dict):
            raise ValueError('invalid candidate entry')
        alias, payload, title, msg = e.get('alias'), e.get('start'), e.get('title'), e.get('message_id')
        if (not isinstance(alias, str) or not _ALIAS.fullmatch(alias)
                or not isinstance(payload, str) or not _START.fullmatch(payload)
                or not bot_links.safe_title(title)
                or type(msg) is not int or msg not in mids):
            raise ValueError('invalid candidate entry')
        names.add(alias)
        pending_valid.append((alias,payload,title.strip(),chat_id,sender_id,msg,posted(e.get('posted_at'))))
    validated = []
    for e in entries:
        if not isinstance(e, dict):
            raise ValueError('invalid entry')
        bot, payload, title, msg = e.get('bot_id'), e.get('start'), e.get('title'), e.get('message_id')
        if (type(bot) is not int or bot <= 0 or not isinstance(payload, str) or not _START.fullmatch(payload)
                or not bot_links.safe_title(title)
                or type(msg) is not int or msg not in mids):
            raise ValueError('invalid entry')
        validated.append((bot, payload, title.strip(), msg,posted(e.get('posted_at'))))
    async with conn.transaction():
        job = await conn.fetchrow('''
            SELECT upper_id,before_id,seen,status,window_max_date,window_seen,boundary_second FROM bot_index_jobs
            WHERE account_id=$1 AND chat_id=$2 AND sender_id=$3 FOR UPDATE
        ''', account_id, chat_id, sender_id)
        if job is None or job['before_id'] != expected_before:
            raise ValueError('stale checkpoint')
        nxt = advance(Snapshot(job['upper_id'], job['before_id'], job['seen'], job['status']), message_ids, exhausted)
        window_values = None
        if window is not None:
            if (not isinstance(window, dict) or type(window.get('max_date')) is not int
                    or type(window.get('seen')) is not int or type(window.get('boundary_second')) is not int
                    or window['max_date'] != job['window_max_date'] or window['seen'] != job['window_seen']
                    or not 0 <= window['boundary_second'] < 2**31
                    or (message_ids and window['boundary_second'] == 0)):
                raise ValueError('invalid or stale window')
            window_seen = job['window_seen'] + len(message_ids)
            max_date = job['window_max_date']
            boundary = window['boundary_second'] if message_ids else job['boundary_second']
            if window_seen >= WINDOW_CAP and not exhausted:
                following = next_window(window_seen, boundary, nxt.before_id, max_date)
                if following is None:
                    nxt = Snapshot(nxt.upper_id, nxt.before_id, nxt.seen, 'partial')
                else:
                    max_date, window_seen = following['max_date'], 0
            window_values = (max_date, window_seen, boundary)
        if names or pending_valid:
            # A page must not be acknowledged if its candidates cannot be
            # queued. Serialize capacity checks across concurrent scanners.
            await conn.execute('SELECT pg_advisory_xact_lock($1)', _CANDIDATE_LOCK)
            existing = {r['alias'] for r in await conn.fetch(
                'SELECT alias FROM bot_candidate_queue WHERE alias=ANY($1::text[])', list(names))}
            new = sorted(names - existing)
            pending = await conn.fetchval("SELECT count(*) FROM bot_candidate_queue WHERE state='pending'")
            if pending + len(new) > MAX_PENDING_CANDIDATES:
                raise CandidateQueueFull('candidate queue is full')
            if new:
                await conn.executemany('INSERT INTO bot_candidate_queue(alias) VALUES($1) ON CONFLICT DO NOTHING',
                                       [(name,) for name in new])
            if pending_valid:
                await conn.executemany('''
                    INSERT INTO bot_index_pending_links(alias,start_payload,title,chat_id,sender_id,message_id,posted_at)
                    VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT(alias,start_payload,chat_id,sender_id,message_id)
                    DO UPDATE SET posted_at=COALESCE(bot_index_pending_links.posted_at,EXCLUDED.posted_at)
                ''', pending_valid)
                if await conn.fetchval('SELECT count(*) FROM bot_index_pending_links') > MAX_PENDING_LINKS:
                    raise CandidateQueueFull('pending link queue is full')
        if validated:
            await conn.executemany('''
                INSERT INTO bot_index_resources(bot_id,start_payload,title) VALUES($1,$2,$3)
                ON CONFLICT(bot_id,start_payload) DO NOTHING
            ''', [(bot, payload, title) for bot, payload, title, _, _date in validated])
            await conn.executemany('''
                INSERT INTO bot_index_origins(bot_id,start_payload,chat_id,sender_id,message_id,posted_at,observed_title)
                VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT(bot_id,start_payload,chat_id,sender_id,message_id)
                DO UPDATE SET posted_at=COALESCE(bot_index_origins.posted_at,EXCLUDED.posted_at),
                  central_reported_at=CASE WHEN bot_index_origins.observed_title IS DISTINCT FROM EXCLUDED.observed_title THEN NULL ELSE bot_index_origins.central_reported_at END,
                  central_retry_after=CASE WHEN bot_index_origins.observed_title IS DISTINCT FROM EXCLUDED.observed_title THEN NULL ELSE bot_index_origins.central_retry_after END,
                  observed_title=EXCLUDED.observed_title
            ''', [(bot, payload, chat_id, sender_id, msg, date, title) for bot, payload, title, msg, date in validated])
        await conn.execute('''
            UPDATE bot_index_jobs SET before_id=$4,seen=$5,status=$6,updated_at=now(),
                partial_retries=CASE WHEN $4<before_id THEN 0 ELSE partial_retries END,
                partial_retry_after=CASE WHEN $6='partial' THEN now()+make_interval(secs=>
                    LEAST(604800,3600*power(2,LEAST(CASE WHEN $4<before_id THEN 0 ELSE partial_retries END,7))::integer))
                    ELSE NULL END
            WHERE account_id=$1 AND chat_id=$2 AND sender_id=$3
        ''', account_id, chat_id, sender_id, nxt.before_id, nxt.seen, nxt.status)
        if window_values is not None:
            await conn.execute('''
                UPDATE bot_index_jobs SET window_max_date=$4,window_seen=$5,boundary_second=$6
                WHERE account_id=$1 AND chat_id=$2 AND sender_id=$3
            ''', account_id, chat_id, sender_id, *window_values)
    return nxt
