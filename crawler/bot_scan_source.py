"""One resumable page for a subscribed and verified public source.

The caller must first hold a central source-work lease. This function is not
scheduled by itself and does not claim that a partial snapshot is complete.
"""
import bot_fetch
import bot_index
import bot_peers
import bot_scan_page
import bot_scan

_SOURCE = '''
    SELECT b.username,s.chat_username,s.sender_username
    FROM bot_index_public_sources s
    JOIN bot_index_bots b ON b.bot_id=s.bot_id
    JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id
    JOIN bot_account_dialogs d ON d.account_id=sub.account_id AND d.bot_id=sub.bot_id
    WHERE sub.account_id=$1 AND s.bot_id=$2 AND s.chat_id=$3 AND s.sender_id=$4
      AND b.verified AND b.health='live'
'''
_ALIASES = '''
    SELECT b.bot_id,a.alias AS username FROM bot_index_public_sources s
    JOIN bot_index_bots b ON b.bot_id=s.bot_id
    JOIN bot_index_bot_aliases a ON a.bot_id=b.bot_id
    WHERE s.chat_id=$1 AND s.sender_id=$2 AND b.verified AND b.health='live'
'''


async def scan_one(pool, client, limited_call, account_id, bot_id, chat_id, sender_id,
                   resolve=bot_peers.resolve_source, fetch=bot_fetch.search_page):
    if (type(account_id) is not int or not 0 < account_id < 2**63
            or type(bot_id) is not int or not 0 < bot_id < 2**63
            or type(chat_id) is not int or not -(2**63) < chat_id < 0
            or type(sender_id) is not int or not 0 < sender_id < 2**63):
        raise ValueError('invalid scan identity')
    async with pool.acquire() as conn:
        source = await conn.fetchrow(_SOURCE, account_id, bot_id, chat_id, sender_id)
        if source is None:
            return 'unavailable'
        aliases = {r['username']:r['bot_id'] for r in await conn.fetch(_ALIASES, chat_id, sender_id)}
        if aliases.get(source['username']) != bot_id:
            raise ValueError('inconsistent verified aliases')
        job = await conn.fetchrow('''
            SELECT upper_id,before_id,status,window_max_date,window_seen,boundary_second,seen,initial_count,incremental_floor
            FROM bot_index_jobs WHERE account_id=$1 AND chat_id=$2 AND sender_id=$3
        ''', account_id, chat_id, sender_id)
        if job and job['status']=='partial':
            # An empty page can arrive just before Telegram's 10,000-result
            # boundary. Move the date window backward without dropping the ID
            # boundary; never repeat a date window that made no progress.
            gap=None
            if job['initial_count'] is None or job['seen']<job['initial_count']:
                gap=bot_scan.next_window_after_gap(job['window_seen'],job['boundary_second'],
                                                  job['before_id'],job['window_max_date'])
            next_date=gap['max_date'] if gap else None
            job=await conn.fetchrow('''UPDATE bot_index_jobs SET status='running',
                partial_retries=CASE WHEN $6::integer IS NOT NULL THEN 0 ELSE LEAST(partial_retries+1,20) END,
                window_seen=CASE WHEN $6::integer IS NOT NULL THEN 0 ELSE window_seen END,
                window_max_date=COALESCE($6::integer,window_max_date),updated_at=now()
              WHERE account_id=$1 AND chat_id=$2 AND sender_id=$3 AND status='partial'
                AND before_id=$4 AND window_max_date=$5 AND
                (COALESCE(partial_retry_after,updated_at+interval '1 hour')<=now() OR
                  ($6::integer IS NOT NULL AND updated_at<=now()-interval '5 minutes'))
              RETURNING upper_id,before_id,status,window_max_date,window_seen,boundary_second,seen,initial_count,incremental_floor''',
              account_id,chat_id,sender_id,job['before_id'],job['window_max_date'],next_date)
            if job is None:return 'partial'
        floor = job['incremental_floor'] if job else (await conn.fetchval('''SELECT upper_id FROM bot_index_scan_watermarks
            WHERE account_id=$1 AND chat_id=$2 AND sender_id=$3''',account_id,chat_id,sender_id) or 0)
    if job and job['status'] in ('partial', 'complete'):
        return job['status']
    chat_peer, sender_peer = await resolve(client, limited_call, chat_id, source['chat_username'],
                                           sender_id, source['sender_username'])
    before = job['before_id'] if job else 2**31-1
    max_date = job['window_max_date'] if job else 0
    window_seen = job['window_seen'] if job else 0
    messages, total = await fetch(client, limited_call, chat_peer, sender_peer, before, max_date=max_date)
    if floor:
        messages = [message for message in messages if getattr(message,'id',0)>floor]
    if not messages and not job:
        # An empty first search does not establish that the public history is
        # exhausted; a completed prior watermark makes an empty increment safe.
        return 'empty' if floor else 'partial'
    if not job:
        upper = getattr(messages[0], 'id', None)
        if type(upper) is not int or not 0 < upper < 2**31-1:
            raise ValueError('invalid initial snapshot')
        before = upper + 1
    exhausted = bool(job and not messages and (floor>0 or (job['initial_count'] is not None
                     and job['seen'] >= job['initial_count'])))
    reported_count = total if type(total) is int and total >= len(messages) else None

    async def cached_fetch(*args, **kwargs):
        return messages, total

    async def checked_save(conn, account, chat, sender, expected_before, ids, entries, **kwargs):
        async with conn.transaction():
            current = await conn.fetchrow(_SOURCE + ' FOR SHARE OF b,s,sub,d', account, bot_id, chat, sender)
            if current is None or any(current[key] != source[key] for key in
                                      ('username', 'chat_username', 'sender_username')):
                raise ValueError('source or subscription changed during scan')
            current_aliases = {r['username']:r['bot_id'] for r in
                               await conn.fetch(_ALIASES + ' FOR SHARE OF b,s', chat, sender)}
            if aliases != current_aliases:
                raise ValueError('source aliases changed during scan')
            if not job:
                await bot_index.start_snapshot(conn, account, chat, sender, upper, reported_count,incremental_floor=floor)
            result = await bot_index.save_page(conn, account, chat, sender, expected_before, ids, entries, **kwargs)
            if result.status == 'complete':
                await conn.execute('''INSERT INTO bot_index_scan_watermarks(account_id,chat_id,sender_id,upper_id)
                    VALUES($1,$2,$3,$4) ON CONFLICT(account_id,chat_id,sender_id) DO UPDATE
                    SET upper_id=GREATEST(bot_index_scan_watermarks.upper_id,EXCLUDED.upper_id),updated_at=now()''',
                    account,chat,sender,result.upper_id)
            return result

    async with pool.acquire() as conn:
        checkpoint, _ = await bot_scan_page.scan_page(
            conn, client, limited_call, account_id, chat_id, sender_id, chat_peer, sender_peer,
            before, aliases, max_date=max_date, window_seen=window_seen, exhausted=exhausted,
            fetch=cached_fetch, save=checked_save)
    return checkpoint.status
