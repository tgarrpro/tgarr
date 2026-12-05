"""Apply bounded public bot-directory deltas atomically with the cursor."""
import re
import asyncio
import json
import os
import random
import time
import urllib.parse
import urllib.request
import zlib
import bot_links

MAX_PAGE = 20
MAX_SOURCES = 8
MAX_ALIASES = 8
MAX_WIRE = 64 * 1024
MAX_INFLATED = 256 * 1024
SYNC_INTERVAL = 6 * 3600
MAX_PAGES_PER_ROUND = 2
RETRY_INTERVAL = 6 * 3600
_NAME = re.compile(r'^[a-z][a-z0-9_]{0,31}$')


def retry_delay(retry,now):
    """Honor a persisted retry including its one-hour random spread."""
    return retry-now if now < retry <= now+max(SYNC_INTERVAL,RETRY_INTERVAL)+3600 else 0


def validate_page(after, page):
    if type(after) is not int or not 0 <= after < 2**63 or not isinstance(page, dict) or page.get('status') != 'ok':
        raise ValueError('invalid directory response')
    items = page.get('items')
    if not isinstance(items, list) or len(items) > MAX_PAGE:
        raise ValueError('invalid directory page')
    seen, last = set(), after
    clean = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('invalid directory entry')
        bot, version, state = item.get('id'), item.get('version'), item.get('state')
        if (type(bot) is not int or not 0 < bot < 2**63 or bot in seen
                or type(version) is not int or not last < version < 2**63
                or state not in ('live', 'dead')):
            raise ValueError('invalid directory entry')
        seen.add(bot)
        last = version
        if state == 'live':
            username, title = item.get('username'), item.get('title')
            if (not isinstance(username, str) or not _NAME.fullmatch(username)
                    or not bot_links.safe_title(title)):
                raise ValueError('invalid live bot')
            health_generation = item.get('health_generation', 0)
            if type(health_generation) is not int or not 0 <= health_generation < 2**63:
                raise ValueError('invalid bot health generation')
            audience = item.get('audience','sfw')
            if audience not in ('sfw','nsfw'):
                raise ValueError('invalid bot audience')
            aliases = item.get('aliases', [username])
            if (not isinstance(aliases, list) or not 1 <= len(aliases) <= MAX_ALIASES
                    or any(not isinstance(alias, str) or not _NAME.fullmatch(alias) for alias in aliases)
                    or len(set(aliases)) != len(aliases) or username not in aliases):
                raise ValueError('invalid verified aliases')
            sources = item.get('sources', [])
            if not isinstance(sources, list) or len(sources) > MAX_SOURCES:
                raise ValueError('invalid public sources')
            clean_sources, source_keys = [], set()
            for source in sources:
                if not isinstance(source, dict):
                    raise ValueError('invalid public source')
                chat, sender = source.get('chat_id'), source.get('sender_id')
                chat_name, sender_name = source.get('chat_username'), source.get('sender_username')
                generation = source.get('generation', 0)
                if (type(chat) is not int or not -(2**63) < chat < 0
                        or type(sender) is not int or not 0 < sender < 2**63
                        or not isinstance(chat_name, str) or not _NAME.fullmatch(chat_name)
                        or not isinstance(sender_name, str) or not _NAME.fullmatch(sender_name)
                        or type(generation) is not int or not 0 <= generation < 2**63
                        or (chat, sender) in source_keys):
                    raise ValueError('invalid public source')
                source_keys.add((chat, sender))
                clean_sources.append((chat, chat_name, sender, sender_name, generation))
            clean.append((bot, version, state, username, title.strip(), clean_sources, aliases, health_generation, audience))
        else:
            clean.append((bot, version, state, '', '', [], [], -1, 'sfw'))
    if type(page.get('next')) is not int or page['next'] != last:
        raise ValueError('invalid directory cursor')
    return clean, last


async def apply_page(conn, after, page):
    """Reject stale workers; commit entries, tombstones and cursor together."""
    entries, last = validate_page(after, page)
    async with conn.transaction():
        await conn.execute('''
            INSERT INTO config(key,value) VALUES('bot_directory_cursor','0') ON CONFLICT DO NOTHING
        ''')
        current = await conn.fetchval("SELECT value FROM config WHERE key='bot_directory_cursor' FOR UPDATE")
        try:
            current = int(current)
        except (TypeError, ValueError):
            raise ValueError('invalid stored cursor') from None
        if current != after:
            raise ValueError('stale directory cursor')
        for bot, version, state, username, title, sources, aliases, health_generation, audience in entries:
            previous_generation = await conn.fetchval('SELECT health_generation FROM bot_index_bots WHERE bot_id=$1', bot)
            previous_aliases = {r['alias'] for r in await conn.fetch('SELECT alias FROM bot_index_bot_aliases WHERE bot_id=$1',bot)}
            changed = await conn.fetchval('''
                INSERT INTO bot_index_bots(bot_id,username,title,verified,health,directory_version,health_generation,audience)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8)
                ON CONFLICT(bot_id) DO UPDATE SET username=EXCLUDED.username,title=EXCLUDED.title,
                    verified=EXCLUDED.verified,health=EXCLUDED.health,directory_version=EXCLUDED.directory_version,
                    health_generation=EXCLUDED.health_generation,audience=EXCLUDED.audience,verification_scope='central',updated_at=now()
                WHERE bot_index_bots.directory_version < EXCLUDED.directory_version
                RETURNING bot_id
            ''', bot, username, title, state == 'live', state, version, health_generation, audience)
            if changed is not None:
                previous_rows = await conn.fetch('''
                    SELECT chat_id,sender_id,source_generation,source_scope FROM bot_index_public_sources WHERE bot_id=$1
                ''', bot)
                current_sources = {(chat,sender):generation for chat,_,sender,_,generation in sources}
                # An unrelated local-only source is not removed by a central delta.
                # Include it only when the same source is being promoted centrally.
                previous_sources = {(r['chat_id'],r['sender_id']):r['source_generation'] for r in previous_rows
                    if r['source_scope']=='central' or (r['chat_id'],r['sender_id']) in current_sources}
                changed_sources={key for key in previous_sources.keys() | current_sources.keys()
                                 if previous_sources.get(key)!=current_sources.get(key)}
                if previous_aliases != set(aliases) or (previous_generation is not None and previous_generation != health_generation):
                    changed_sources |= {(r['chat_id'],r['sender_id']) for r in previous_rows} | current_sources.keys()
                # A new alias or generation can reveal old messages below an
                # incremental watermark. Restart those histories explicitly.
                for chat,sender in changed_sources:
                    await conn.execute('DELETE FROM bot_index_scan_watermarks WHERE chat_id=$1 AND sender_id=$2',chat,sender)
                    await conn.execute('DELETE FROM bot_index_jobs WHERE chat_id=$1 AND sender_id=$2',chat,sender)
                if previous_generation is not None and previous_generation != health_generation:
                    await conn.execute("UPDATE bot_index_resources SET health='unknown' WHERE bot_id=$1 AND health='live'", bot)
                    await conn.execute('UPDATE bot_index_origins SET central_reported_at=NULL,central_retry_after=NULL WHERE bot_id=$1', bot)
                    for chat, sender in previous_sources.keys() | current_sources.keys():
                        await conn.execute('''UPDATE bot_index_pending_links SET central_reported_at=NULL,central_retry_after=NULL
                            WHERE chat_id=$1 AND sender_id=$2''',chat,sender)
                else:
                    for chat, sender in previous_sources.keys() | current_sources.keys():
                        if previous_sources.get((chat,sender)) != current_sources.get((chat,sender)):
                            await conn.execute('''UPDATE bot_index_origins SET central_reported_at=NULL,central_retry_after=NULL
                                WHERE bot_id=$1 AND chat_id=$2 AND sender_id=$3''', bot,chat,sender)
                            await conn.execute('''UPDATE bot_index_pending_links SET central_reported_at=NULL,central_retry_after=NULL
                                WHERE chat_id=$1 AND sender_id=$2''',chat,sender)
                await conn.execute("DELETE FROM bot_index_public_sources WHERE bot_id=$1 AND source_scope='central'", bot)
                await conn.execute('DELETE FROM bot_index_bot_aliases WHERE bot_id=$1', bot)
                if aliases:
                    # A compacted directory may report a reassigned alias
                    # before the old owner's latest state. Hide that stale
                    # owner until its own subsequent delta is applied.
                    await conn.execute('''
                        UPDATE bot_index_bots SET verified=false,health='unknown'
                        WHERE bot_id IN (SELECT bot_id FROM bot_index_bot_aliases
                                         WHERE alias=ANY($1::text[]) AND bot_id<>$2)
                    ''', aliases, bot)
                    await conn.executemany('''
                        INSERT INTO bot_index_bot_aliases(alias,bot_id) VALUES($1,$2)
                        ON CONFLICT(alias) DO UPDATE SET bot_id=EXCLUDED.bot_id
                    ''',
                                           [(alias, bot) for alias in aliases])
                if sources:
                    await conn.executemany('''
                        INSERT INTO bot_index_public_sources(bot_id,chat_id,chat_username,sender_id,sender_username,source_generation,source_scope)
                        VALUES($1,$2,$3,$4,$5,$6,'central')
                        ON CONFLICT(bot_id,chat_id,sender_id) DO UPDATE SET
                          chat_username=EXCLUDED.chat_username,sender_username=EXCLUDED.sender_username,
                          source_generation=EXCLUDED.source_generation,source_scope='central'
                    ''', [(bot, *source) for source in sources])
        if last != after:
            await conn.execute("UPDATE config SET value=$1,updated_at=now() WHERE key='bot_directory_cursor'", str(last))
    return last


def fetch_page(base_url, after, with_wire=False):
    """One bounded anonymous request; no Telegram session or install ID is sent."""
    query = urllib.parse.urlencode({'after': after, 'limit': MAX_PAGE})
    request = urllib.request.Request(base_url.rstrip('/') + '/api/v1/bots/delta?' + query,
                                     headers={'User-Agent': 'tgarr/bot-directory', 'Accept-Encoding': 'gzip'})
    with urllib.request.urlopen(request, timeout=30) as response:
        encoding = response.headers.get('content-encoding', '').lower()
        raw = response.read(MAX_WIRE + 1)
    wire_bytes = len(raw)
    if wire_bytes > MAX_WIRE:
        raise ValueError('directory response too large')
    if encoding == 'gzip':
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = d.decompress(raw, MAX_INFLATED + 1)
        if len(raw) > MAX_INFLATED or d.unconsumed_tail or d.unused_data or not d.eof:
            raise ValueError('invalid or oversized compressed directory')
    elif encoding:
        raise ValueError('unsupported directory encoding')
    page = json.loads(raw)
    return (page,wire_bytes) if with_wire else page


async def sync_once(pool, base_url, fetch=fetch_page, budget_limit=None):
    """At most two pages per round; partial progress is durable on any error."""
    async with pool.acquire() as conn:
        value = await conn.fetchval("SELECT value FROM config WHERE key='bot_directory_cursor'")
    try:
        cursor = int(value or '0')
    except (ValueError, TypeError):
        raise ValueError('invalid stored cursor') from None
    for _ in range(MAX_PAGES_PER_ROUND):
        if budget_limit is None:
            page = await asyncio.to_thread(fetch, base_url, cursor)
        else:
            import central_download_budget as budget
            async with pool.acquire() as conn:
                token = await budget.reserve(conn,budget_limit)
            if token is None:
                raise RuntimeError('central download budget exhausted')
            page,wire = await asyncio.to_thread(fetch,base_url,cursor,True)
            try:
                async with pool.acquire() as conn:
                    await budget.settle(conn,token,wire)
            except Exception:
                pass  # uncertain settlement retains the full reservation
        async with pool.acquire() as conn:
            cursor = await apply_page(conn, cursor, page)
        if len(page['items']) < MAX_PAGE:
            break
    async with pool.acquire() as conn:
        await conn.execute('''
            INSERT INTO config(key,value) VALUES('bot_directory_checked_at',$1)
            ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()
        ''', str(int(time.time())))
    return cursor


async def worker(pool, base_url, log):
    """Persisted six-hour cadence, bounded pages, jitter and failure backoff."""
    await asyncio.sleep(random.uniform(180, 600))
    while True:
        try:
            async with pool.acquire() as conn:
                value = await conn.fetchval("SELECT value FROM config WHERE key='bot_directory_checked_at'")
                retry = await conn.fetchval("SELECT value FROM config WHERE key='bot_directory_retry_after'")
            try:
                last = int(value or 0)
            except (ValueError, TypeError):
                last = 0
            now = time.time()
            try:
                retry = int(retry or 0)
            except (ValueError, TypeError):
                retry = 0
            delay = retry_delay(retry,now)
            if delay:
                await asyncio.sleep(delay)
                continue
            if last > now + 300:
                last = 0
            remaining = max(0, SYNC_INTERVAL - max(0, now - last)) if last else 0
            if remaining:
                await asyncio.sleep(remaining + random.uniform(0, 3600))
                continue
            import central_download_budget as budget
            limit=budget.daily_limit(os.environ.get('TGARR_CENTRAL_DOWNLOAD_DAILY_BYTES'))
            await sync_once(pool, base_url, budget_limit=limit)
            async with pool.acquire() as conn:
                await conn.execute("DELETE FROM config WHERE key='bot_directory_retry_after'")
            await asyncio.sleep(SYNC_INTERVAL + random.uniform(0, 3600))
        except Exception as e:
            log.info('[bot-directory] sync deferred: %s', str(e)[:160])
            delay = RETRY_INTERVAL + random.uniform(0, 3600)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''
                        INSERT INTO config(key,value) VALUES('bot_directory_retry_after',$1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()
                    ''', str(int(time.time() + delay)))
            except Exception:
                pass
            await asyncio.sleep(delay)
