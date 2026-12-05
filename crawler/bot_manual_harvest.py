"""Account-local candidates from an explicitly authorized resource-bot dialog.

The dialog and its message identifiers are never sent to the center. Entries
are unverified candidates and must not be served as files or federated here.
"""
import asyncio
import re
from datetime import datetime, timezone, timedelta
import bot_links
import bot_media
import bot_target_queue

SCHEMA='''
CREATE TABLE IF NOT EXISTS bot_direct_permissions (
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,enabled BOOLEAN NOT NULL DEFAULT false,
 adapter TEXT NOT NULL,updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(account_id,bot_id)
);
CREATE TABLE IF NOT EXISTS bot_direct_candidates (
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,start_payload TEXT NOT NULL,title TEXT NOT NULL,
 bot_message_id BIGINT NOT NULL,observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(account_id,bot_id,start_payload)
);
CREATE TABLE IF NOT EXISTS bot_direct_harvest_jobs (
 id BIGSERIAL PRIMARY KEY,account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,query TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','running','done','deferred')),
 result_count INTEGER NOT NULL DEFAULT 0,updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE bot_direct_harvest_jobs ADD COLUMN IF NOT EXISTS request_message_id BIGINT;
ALTER TABLE bot_direct_harvest_jobs ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE bot_direct_harvest_jobs ADD COLUMN IF NOT EXISTS retry_after TIMESTAMPTZ;
CREATE UNIQUE INDEX IF NOT EXISTS bot_direct_harvest_request ON bot_direct_harvest_jobs(account_id,bot_id,request_message_id)
 WHERE request_message_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS bot_direct_navigation (
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,bot_message_id BIGINT NOT NULL,
 has_next BOOLEAN NOT NULL,has_previous BOOLEAN NOT NULL,page_number INTEGER,page_total INTEGER,
 observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(account_id,bot_id,bot_message_id)
);
CREATE TABLE IF NOT EXISTS bot_direct_passive_scan (
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,last_scan_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(account_id,bot_id)
);
'''


async def ensure_schema(conn):
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',825013746634)
        await conn.execute(SCHEMA)


def matching_entries(message,bot,query,aliases):
    if (not bot_target_queue.valid_query(query) or type(bot) is not int or bot<=0
            or getattr(getattr(message,'chat',None),'id',None)!=bot
            or getattr(getattr(message,'from_user',None),'id',None)!=bot):
        return []
    mid=getattr(message,'id',None)
    if type(mid) is not int or not 0<mid<2**31: return []
    normal=lambda s:''.join(c.casefold() for c in s if c.isalnum())
    wanted=normal(query)
    if len(wanted)<2: return []
    return [entry for entry in bot_links.extract_message(message,aliases)
            if entry['bot_id']==bot and wanted in normal(entry['title']) and bot_links.safe_title(entry['title'])]


def navigation_shape(message):
    markup=getattr(message,'reply_markup',None)
    labels=[str(getattr(button,'text','') or '') for row in (getattr(markup,'inline_keyboard',None) or []) for button in row]
    next_page=any(re.search(r'下一页|下一頁|下页|下頁|\bnext\b|[>›»▶➡]',label,re.I) for label in labels)
    previous=any(re.search(r'上一页|上一頁|上页|上頁|\bprev(?:ious)?\b|[<‹«◀⬅]',label,re.I) for label in labels)
    fractions=[(int(a),int(b)) for label in labels for a,b in re.findall(r'(?<!\d)(\d{1,4})\s*/\s*(\d{1,4})(?!\d)',label)
               if 0<int(a)<=int(b)<=1000]
    number,total=fractions[0] if len(set(fractions))==1 else (None,None)
    return bool(next_page),bool(previous),number,total


def historical_file_replies(messages,account,bot,now=None):
    """Correlate only explicit replies to a recent account-owned start."""
    now=now or datetime.now(timezone.utc)
    starts={}
    for message in messages[:20]:
        mid=getattr(message,'id',None); text=getattr(message,'text',None)
        date=getattr(message,'date',None)
        if (type(mid) is not int or not 0<mid<2**31 or
            getattr(getattr(message,'chat',None),'id',None)!=bot or
            not (getattr(message,'outgoing',False) or getattr(getattr(message,'from_user',None),'id',None)==account) or
            not isinstance(text,str) or not text.startswith('/start ') or not isinstance(date,datetime)):
            continue
        payload=text[7:].strip()
        if not bot_media._START.fullmatch(payload): continue
        if date.tzinfo is None: date=date.replace(tzinfo=timezone.utc)
        if not now-timedelta(hours=24)<=date<=now: continue
        starts[mid]=(payload,date)
    matches={}
    for message in messages[:20]:
        rid=bot_media._reply_id(message)
        if (rid not in starts or getattr(getattr(message,'chat',None),'id',None)!=bot or
            getattr(getattr(message,'from_user',None),'id',None)!=bot or bot_media._media(message) is None):
            continue
        matches[rid]=matches.get(rid,0)+1
    return [(starts[rid][0],rid,starts[rid][1]) for rid,count in matches.items() if count==1]


async def harvest_once(pool,client,limited_call,account,bot,query,history=bot_media._recent_history,request_id=None):
    if (type(account) is not int or not 0<account<2**63 or type(bot) is not int or not 0<bot<2**63
            or (query is not None and not bot_target_queue.valid_query(query))):
        raise ValueError('invalid request')
    if request_id is not None and (type(request_id) is not int or not 0<request_id<2**31): raise ValueError('invalid request')
    background=query is None
    async with pool.acquire() as conn:
        eligible=await conn.fetchrow('''SELECT b.username FROM bot_direct_permissions p
            JOIN bot_index_bots b ON b.bot_id=p.bot_id AND b.verified AND b.health='live'
            JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id AND sub.account_id=p.account_id
            WHERE p.account_id=$1 AND p.bot_id=$2 AND p.enabled AND p.adapter='sotv-v1'
              AND NOT EXISTS(SELECT 1 FROM bot_media_bot_backoff z
                  WHERE z.account_id=p.account_id AND z.bot_id=p.bot_id AND z.retry_after>now())
              AND EXISTS(SELECT 1 FROM bot_index_bot_aliases a WHERE a.bot_id=b.bot_id AND a.alias='sotv')
              AND EXISTS(SELECT 1 FROM bot_index_public_sources s WHERE s.bot_id=b.bot_id)
              AND EXISTS(SELECT 1 FROM bot_media_requests r WHERE r.account_id=p.account_id AND r.bot_id=b.bot_id
                AND r.state='ready' AND r.file_unique_id IS NOT NULL AND r.media_verified_at>now()-interval '45 days'
                AND r.verified_bot_generation=b.health_generation)''',account,bot)
        if not eligible: return 0
        aliases={r['alias']:bot for r in await conn.fetch('SELECT alias FROM bot_index_bot_aliases WHERE bot_id=$1',bot)}
    async with bot_media._lock(account,bot):
        me=await asyncio.wait_for(limited_call('get_me',client.get_me,wait=False,user=not background),5)
        if getattr(me,'id',None)!=account: return 0
        user=await asyncio.wait_for(limited_call('resolveUsername',lambda:client.get_users(eligible['username']),
                                                username=eligible['username'],wait=False,user=not background),5)
        if getattr(user,'id',None)!=bot or getattr(user,'is_bot',None) is not True: return 0
        messages=await asyncio.wait_for(limited_call('get_chat_history',lambda:history(client,bot),wait=False,user=not background),10)
        if query is None:
            # Recover existing exact replies without sending anything. The
            # normal verifier rechecks account, provenance and media before
            # a candidate can become a file or be contributed.
            pairs=historical_file_replies(messages,account,bot)
            if pairs:
                async with pool.acquire() as conn,conn.transaction():
                    for payload,request_id,sent_at in pairs:
                        await conn.execute('''UPDATE bot_media_requests r SET verification_request_id=$4,
                            verification_sent_at=$5,verification_retry_after=now()
                            WHERE r.account_id=$1 AND r.bot_id=$2 AND r.start_payload=$3
                              AND r.state='skipped' AND r.auto_index
                              AND EXISTS(SELECT 1 FROM bot_direct_permissions p
                                JOIN bot_index_subscriptions s ON s.account_id=p.account_id AND s.bot_id=p.bot_id
                                JOIN bot_index_bots b ON b.bot_id=p.bot_id AND b.verified AND b.health='live'
                                WHERE p.account_id=$1 AND p.bot_id=$2 AND p.enabled AND p.adapter='sotv-v1')''',
                            account,bot,payload,request_id,sent_at)
            # Passive mode only follows the latest actual user-authored text;
            # bot commands and earlier/interleaved conversations are excluded.
            outgoing=[m for m in messages[:20] if type(getattr(m,'id',None)) is int
                and getattr(getattr(m,'chat',None),'id',None)==bot
                and (getattr(m,'outgoing',False) or getattr(getattr(m,'from_user',None),'id',None)==account)]
            if not outgoing: return 0
            request=max(outgoing,key=lambda m:m.id)
            query=getattr(request,'text',None)
            if not bot_target_queue.valid_query(query) or query.strip().startswith('/'): return 0
            request_id=request.id
        if request_id is not None and any(type(getattr(m,'id',None)) is int and m.id>request_id
            and getattr(getattr(m,'chat',None),'id',None)==bot
            and (getattr(m,'outgoing',False) or getattr(getattr(m,'from_user',None),'id',None)==account)
            for m in messages[:20]): return 0
        entries=[]; navigation=[]
        for message in messages[:20]:
            if request_id is not None and (type(getattr(message,'id',None)) is not int or message.id<=request_id): continue
            matched=matching_entries(message,bot,query,aliases)
            if matched:
                navigation.append((account,bot,message.id,*navigation_shape(message)))
            for entry in matched:
                entries.append((account,bot,entry['start'],entry['title'],message.id))
        if not entries: return 0
        async with pool.acquire() as conn,conn.transaction():
            permitted=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM bot_direct_permissions p
                JOIN bot_index_subscriptions s ON s.account_id=p.account_id AND s.bot_id=p.bot_id
                JOIN bot_index_bots b ON b.bot_id=p.bot_id AND b.verified AND b.health='live'
                WHERE p.account_id=$1 AND p.bot_id=$2 AND p.enabled AND p.adapter='sotv-v1')''',account,bot)
            if not permitted: return 0
            await conn.executemany('''INSERT INTO bot_direct_candidates(account_id,bot_id,start_payload,title,bot_message_id)
                VALUES($1,$2,$3,$4,$5) ON CONFLICT(account_id,bot_id,start_payload) DO UPDATE
                SET title=EXCLUDED.title,bot_message_id=EXCLUDED.bot_message_id,observed_at=now()''',entries)
            await conn.executemany('''INSERT INTO bot_direct_navigation(account_id,bot_id,bot_message_id,has_next,has_previous,page_number,page_total)
                VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT(account_id,bot_id,bot_message_id) DO UPDATE
                SET has_next=EXCLUDED.has_next,has_previous=EXCLUDED.has_previous,page_number=EXCLUDED.page_number,
                    page_total=EXCLUDED.page_total,observed_at=now()''',navigation)
        return len(entries)


async def observe_outgoing(pool,account,message):
    """Queue a user-authored bot search locally; never record other dialogs."""
    if type(account) is not int or not 0<account<2**63 or not getattr(message,'outgoing',False): return False
    chat=getattr(message,'chat',None); bot=getattr(chat,'id',None)
    kind=getattr(getattr(chat,'type',None),'name',None)
    sender=getattr(getattr(message,'from_user',None),'id',None)
    mid=getattr(message,'id',None); query=getattr(message,'text',None)
    if (kind!='BOT' or sender not in (None,account) or type(bot) is not int or not 0<bot<2**63
        or type(mid) is not int or not 0<mid<2**31 or not bot_target_queue.valid_query(query)
        or query.strip().startswith('/')): return False
    async with pool.acquire() as conn:
        value=await conn.fetchval('''INSERT INTO bot_direct_harvest_jobs(account_id,bot_id,query,request_message_id,retry_after)
            SELECT $1,$2,$3,$4,now()+interval '4 seconds' FROM bot_direct_permissions p
            JOIN bot_index_bots b ON b.bot_id=p.bot_id AND b.verified AND b.health='live'
            JOIN bot_index_subscriptions s ON s.account_id=p.account_id AND s.bot_id=p.bot_id
            WHERE p.account_id=$1 AND p.bot_id=$2 AND p.enabled AND p.adapter='sotv-v1'
              AND EXISTS(SELECT 1 FROM bot_index_bot_aliases a WHERE a.bot_id=p.bot_id AND a.alias='sotv')
              AND EXISTS(SELECT 1 FROM bot_index_public_sources o WHERE o.bot_id=p.bot_id)
              AND EXISTS(SELECT 1 FROM bot_media_requests r WHERE r.account_id=$1 AND r.bot_id=$2
                AND r.state='ready' AND r.file_unique_id IS NOT NULL AND r.media_verified_at>now()-interval '45 days'
                AND r.verified_bot_generation=b.health_generation)
              AND NOT EXISTS(SELECT 1 FROM bot_direct_search_jobs j WHERE j.account_id=$1 AND j.bot_id=$2
                AND (j.state='sending' OR j.request_message_id=$4))
              AND (SELECT count(*) FROM bot_direct_harvest_jobs q WHERE q.account_id=$1 AND q.state IN ('pending','running'))<20
            ON CONFLICT DO NOTHING RETURNING id''',account,bot,query.strip(),mid)
    return bool(value)


async def observe_reply(pool,account,message):
    """Capture a live or edited page belonging to an authorized manual query."""
    if type(account) is not int or not 0<account<2**63 or getattr(message,'outgoing',False): return 0
    chat=getattr(message,'chat',None); bot=getattr(chat,'id',None)
    sender=getattr(getattr(message,'from_user',None),'id',None); mid=getattr(message,'id',None)
    if (getattr(getattr(chat,'type',None),'name',None)!='BOT' or type(bot) is not int or bot<=0
            or sender!=bot or type(mid) is not int or not 0<mid<2**31): return 0
    async with pool.acquire() as conn,conn.transaction():
        job=await conn.fetchrow('''SELECT q.query FROM bot_direct_harvest_jobs q
            JOIN bot_direct_permissions p ON p.account_id=q.account_id AND p.bot_id=q.bot_id AND p.enabled AND p.adapter='sotv-v1'
            JOIN bot_index_bots b ON b.bot_id=q.bot_id AND b.verified AND b.health='live'
            JOIN bot_index_subscriptions s ON s.account_id=q.account_id AND s.bot_id=q.bot_id
            WHERE q.account_id=$1 AND q.bot_id=$2 AND q.request_message_id<$3
              AND q.updated_at>now()-interval '24 hours'
              AND EXISTS(SELECT 1 FROM bot_index_bot_aliases a WHERE a.bot_id=q.bot_id AND a.alias='sotv')
              AND EXISTS(SELECT 1 FROM bot_index_public_sources o WHERE o.bot_id=q.bot_id)
              AND EXISTS(SELECT 1 FROM bot_media_requests r WHERE r.account_id=q.account_id AND r.bot_id=q.bot_id
                AND r.state='ready' AND r.file_unique_id IS NOT NULL AND r.media_verified_at>now()-interval '45 days'
                AND r.verified_bot_generation=b.health_generation)
            ORDER BY q.request_message_id DESC LIMIT 1''',account,bot,mid)
        if not job: return 0
        aliases={r['alias']:bot for r in await conn.fetch('SELECT alias FROM bot_index_bot_aliases WHERE bot_id=$1',bot)}
        matched=matching_entries(message,bot,job['query'],aliases)
        if not matched: return 0
        entries=[(account,bot,x['start'],x['title'],mid) for x in matched]
        await conn.executemany('''INSERT INTO bot_direct_candidates(account_id,bot_id,start_payload,title,bot_message_id)
            VALUES($1,$2,$3,$4,$5) ON CONFLICT(account_id,bot_id,start_payload) DO UPDATE
            SET title=EXCLUDED.title,bot_message_id=EXCLUDED.bot_message_id,observed_at=now()''',entries)
        shape=navigation_shape(message)
        await conn.execute('''INSERT INTO bot_direct_navigation(account_id,bot_id,bot_message_id,has_next,has_previous,page_number,page_total)
            VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT(account_id,bot_id,bot_message_id) DO UPDATE
            SET has_next=EXCLUDED.has_next,has_previous=EXCLUDED.has_previous,page_number=EXCLUDED.page_number,
                page_total=EXCLUDED.page_total,observed_at=now()''',account,bot,mid,*shape)
        return len(entries)


async def worker(pool,client,limited_call,account,log):
    async with pool.acquire() as conn:
        await conn.execute('''UPDATE bot_direct_harvest_jobs SET
            state=CASE WHEN attempts<3 THEN 'pending' ELSE 'deferred' END,
            retry_after=CASE WHEN attempts<3 THEN now()+interval '30 seconds' ELSE NULL END,updated_at=now()
            WHERE account_id=$1 AND state='running' ''',account)
    next_passive=0.0; next_cleanup=0.0
    while True:
        try:
            async with pool.acquire() as conn:
                if asyncio.get_running_loop().time()>=next_cleanup:
                    next_cleanup=asyncio.get_running_loop().time()+3600
                    await conn.execute('''DELETE FROM bot_direct_harvest_jobs WHERE account_id=$1
                        AND state IN ('done','deferred') AND updated_at<now()-interval '24 hours' ''',account)
                row=await conn.fetchrow('''UPDATE bot_direct_harvest_jobs SET state='running',attempts=attempts+1,updated_at=now()
                    WHERE id=(SELECT h.id FROM bot_direct_harvest_jobs h WHERE h.account_id=$1 AND h.state='pending'
                    AND (h.retry_after IS NULL OR h.retry_after<=now())
                    AND NOT EXISTS(SELECT 1 FROM bot_media_bot_backoff z
                        WHERE z.account_id=h.account_id AND z.bot_id=h.bot_id AND z.retry_after>now())
                    ORDER BY h.id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING id,bot_id,query,request_message_id,attempts''',account)
            if not row:
                if asyncio.get_running_loop().time()>=next_passive:
                    next_passive=asyncio.get_running_loop().time()+600
                    async with pool.acquire() as conn:
                        busy=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM downloads WHERE status IN ('pending','downloading'))
                            OR EXISTS(SELECT 1 FROM bot_media_requests r WHERE r.account_id=$1 AND
                                (r.state='running' OR r.download_state IN ('pending','downloading') OR
                                 (r.state='pending' AND NOT EXISTS(SELECT 1 FROM bot_media_bot_backoff z
                                    WHERE z.account_id=r.account_id AND z.bot_id=r.bot_id AND z.retry_after>now()))))
                            OR EXISTS(SELECT 1 FROM bot_direct_search_jobs WHERE account_id=$1 AND state IN ('running','sending'))''',account)
                        bot=None if busy else await conn.fetchval('''SELECT p.bot_id FROM bot_direct_permissions p
                            JOIN bot_index_bots b ON b.bot_id=p.bot_id AND b.verified AND b.health='live'
                            JOIN bot_index_subscriptions s ON s.account_id=p.account_id AND s.bot_id=p.bot_id
                            LEFT JOIN bot_direct_passive_scan scan ON scan.account_id=p.account_id AND scan.bot_id=p.bot_id
                            WHERE p.account_id=$1 AND p.enabled AND p.adapter='sotv-v1'
                              AND NOT EXISTS(SELECT 1 FROM bot_media_bot_backoff z
                                WHERE z.account_id=p.account_id AND z.bot_id=p.bot_id AND z.retry_after>now())
                              AND EXISTS(SELECT 1 FROM bot_index_bot_aliases a WHERE a.bot_id=p.bot_id AND a.alias='sotv')
                              AND EXISTS(SELECT 1 FROM bot_index_public_sources o WHERE o.bot_id=p.bot_id)
                              AND EXISTS(SELECT 1 FROM bot_media_requests r WHERE r.account_id=p.account_id AND r.bot_id=p.bot_id
                                AND r.state='ready' AND r.file_unique_id IS NOT NULL AND r.media_verified_at>now()-interval '45 days'
                                AND r.verified_bot_generation=b.health_generation)
                              AND (scan.last_scan_at IS NULL OR scan.last_scan_at<now()-interval '30 minutes')
                            ORDER BY scan.last_scan_at NULLS FIRST,p.bot_id LIMIT 1''',account)
                        if bot:
                            await conn.execute('''INSERT INTO bot_direct_passive_scan(account_id,bot_id) VALUES($1,$2)
                                ON CONFLICT(account_id,bot_id) DO UPDATE SET last_scan_at=now()''',account,bot)
                    if bot:
                        try: await harvest_once(pool,client,limited_call,account,bot,None)
                        except Exception as error: log.info('[bot-manual-harvest] passive deferred: %s',type(error).__name__)
                await asyncio.sleep(5); continue
            try:
                count=await harvest_once(pool,client,limited_call,account,row['bot_id'],row['query'],request_id=row['request_message_id'])
                state='done' if count else ('pending' if row['attempts']<3 else 'deferred')
            except Exception:
                count=0; state='pending' if row['attempts']<3 else 'deferred'
            async with pool.acquire() as conn:
                await conn.execute('''UPDATE bot_direct_harvest_jobs SET state=$2,result_count=$3,
                    retry_after=CASE WHEN $2='pending' THEN now()+interval '30 seconds' ELSE NULL END,updated_at=now()
                    WHERE id=$1 AND state='running' ''',row['id'],state,count)
        except Exception as error:
            log.info('[bot-manual-harvest] deferred: %s',type(error).__name__)
            await asyncio.sleep(30)
