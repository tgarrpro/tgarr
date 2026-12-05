"""Durable local state for explicitly authorized direct-bot title searches.

This store never sends network requests or exports private dialog metadata.
"""
import re
import bot_links
import bot_target_queue

SCHEMA='''
CREATE TABLE IF NOT EXISTS bot_direct_search_jobs (
 id BIGSERIAL PRIMARY KEY,account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,query TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','running','sending','partial','complete','ambiguous','superseded')),
 request_message_id BIGINT,cursor_message_id BIGINT,cursor_digest TEXT,pages INTEGER NOT NULL DEFAULT 0,
 callback_inflight BOOLEAN NOT NULL DEFAULT false,retry_after TIMESTAMPTZ,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS bot_direct_one_running ON bot_direct_search_jobs(account_id,bot_id)
 WHERE state IN ('running','sending');
CREATE UNIQUE INDEX IF NOT EXISTS bot_direct_one_active_query ON bot_direct_search_jobs(account_id,bot_id,query)
 WHERE state IN ('pending','running','sending','partial','ambiguous');
CREATE TABLE IF NOT EXISTS bot_direct_seen_pages (
 job_id BIGINT NOT NULL REFERENCES bot_direct_search_jobs(id) ON DELETE CASCADE,
 digest TEXT NOT NULL,PRIMARY KEY(job_id,digest)
);
'''


async def ensure_schema(conn):
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',825013746635)
        await conn.execute(SCHEMA)
        await conn.execute("ALTER TABLE bot_direct_search_jobs ADD COLUMN IF NOT EXISTS cursor_page INTEGER")
        await conn.execute("ALTER TABLE bot_direct_search_jobs ADD COLUMN IF NOT EXISTS cursor_page_total INTEGER")
        await conn.execute('''ALTER TABLE bot_direct_search_jobs DROP CONSTRAINT IF EXISTS bot_direct_search_jobs_state_check;
            ALTER TABLE bot_direct_search_jobs ADD CONSTRAINT bot_direct_search_jobs_state_check
              CHECK(state IN ('pending','running','sending','partial','complete','ambiguous','superseded'))''')


async def enqueue(conn,account,bot,query):
    if (type(account) is not int or not 0<account<2**63 or type(bot) is not int or not 0<bot<2**63
            or not bot_target_queue.valid_query(query)):
        raise ValueError('invalid direct search')
    # Explicit adapter consent, verified identity/source and a previous
    # account-local verified file are all mandatory. Never infer from dialogs.
    query=query.strip()
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',825013746636)
        # A fresh user-initiated query can start over only after a cooling-off
        # period. Preserve the old uncertain traversal as incomplete history.
        await conn.execute('''UPDATE bot_direct_search_jobs SET state='superseded',updated_at=now()
            WHERE account_id=$1 AND bot_id=$2 AND query=$3 AND state='ambiguous'
              AND updated_at<now()-interval '24 hours' ''',account,bot,query)
        return await conn.fetchval('''INSERT INTO bot_direct_search_jobs(account_id,bot_id,query)
        SELECT $1,$2,$3 FROM bot_direct_permissions p JOIN bot_index_bots b
          ON b.bot_id=p.bot_id AND b.verified AND b.health='live'
        JOIN bot_index_subscriptions s ON s.account_id=p.account_id AND s.bot_id=p.bot_id
        WHERE p.account_id=$1 AND p.bot_id=$2 AND p.enabled AND p.adapter='sotv-v1'
          AND length(regexp_replace(lower($3),'[^[:alnum:]]','','g'))>=2
          AND EXISTS(SELECT 1 FROM bot_index_bot_aliases a WHERE a.bot_id=b.bot_id AND a.alias='sotv')
          AND EXISTS(SELECT 1 FROM bot_index_public_sources o WHERE o.bot_id=b.bot_id)
          AND EXISTS(SELECT 1 FROM bot_media_requests r WHERE r.account_id=$1 AND r.bot_id=$2
            AND r.state='ready' AND r.file_unique_id IS NOT NULL AND r.media_verified_at>now()-interval '45 days'
            AND r.verified_bot_generation=b.health_generation
            AND strpos(regexp_replace(lower(coalesce(r.source_title,'') || ' ' || coalesce(r.file_name,'')),
              '[^[:alnum:]]','','g'),regexp_replace(lower($3),'[^[:alnum:]]','','g'))>0)
          AND NOT EXISTS(SELECT 1 FROM bot_direct_search_jobs old WHERE old.account_id=$1 AND old.bot_id=$2 AND old.query=$3
            AND (old.state NOT IN ('complete','superseded') OR
                 (old.state='complete' AND old.updated_at>now()-interval '24 hours')))
        ON CONFLICT DO NOTHING RETURNING id''',account,bot,query)


async def claim(conn,account):
    if type(account) is not int or not 0<account<2**63: raise ValueError('invalid account')
    return await conn.fetchrow('''UPDATE bot_direct_search_jobs j SET state='running',updated_at=now()
        WHERE j.id=(SELECT x.id FROM bot_direct_search_jobs x WHERE x.account_id=$1
          AND x.state IN ('pending','partial') AND (x.retry_after IS NULL OR x.retry_after<=now())
          AND NOT x.callback_inflight AND NOT EXISTS(SELECT 1 FROM bot_media_bot_backoff z
            WHERE z.account_id=x.account_id AND z.bot_id=x.bot_id AND z.retry_after>now())
          AND NOT EXISTS(SELECT 1 FROM bot_direct_search_jobs active
            WHERE active.account_id=x.account_id AND active.bot_id=x.bot_id AND active.state IN ('running','sending'))
          ORDER BY x.id LIMIT 1 FOR UPDATE SKIP LOCKED)
        RETURNING j.*''',account)


async def claim_reconcile(conn,account):
    """Claim only a timed-out callback with an explicitly numbered last page."""
    if type(account) is not int or not 0<account<2**63: raise ValueError('invalid account')
    return await conn.fetchrow('''UPDATE bot_direct_search_jobs j SET state='running',
        retry_after=now()+interval '24 hours',updated_at=now()
        WHERE j.id=(SELECT x.id FROM bot_direct_search_jobs x WHERE x.account_id=$1
          AND x.state='ambiguous' AND x.callback_inflight AND x.request_message_id IS NOT NULL
          AND x.cursor_message_id IS NOT NULL AND x.cursor_page IS NOT NULL AND x.cursor_page_total IS NOT NULL
          AND x.cursor_page<x.cursor_page_total AND (x.retry_after IS NULL OR x.retry_after<=now())
          AND NOT EXISTS(SELECT 1 FROM bot_media_bot_backoff z WHERE z.account_id=x.account_id
            AND z.bot_id=x.bot_id AND z.retry_after>now())
          AND NOT EXISTS(SELECT 1 FROM bot_direct_search_jobs active WHERE active.account_id=x.account_id
            AND active.bot_id=x.bot_id AND active.state IN ('running','sending'))
          ORDER BY x.id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING j.*''',account)


async def begin_send(conn,account,job_id):
    return bool(await conn.fetchval('''UPDATE bot_direct_search_jobs SET state='sending',updated_at=now()
        WHERE id=$1 AND account_id=$2 AND state='running' AND request_message_id IS NULL RETURNING id''',job_id,account))


async def sent(conn,account,job_id,message_id):
    if type(message_id) is not int or not 0<message_id<2**31: raise ValueError('invalid request message')
    return bool(await conn.fetchval('''UPDATE bot_direct_search_jobs SET state='running',request_message_id=$3,updated_at=now()
        WHERE id=$1 AND account_id=$2 AND state='sending' AND request_message_id IS NULL RETURNING id''',job_id,account,message_id))


async def defer_unsent(conn,account,job_id,seconds=300):
    if type(seconds) is not int or not 1<=seconds<=86400: raise ValueError('invalid delay')
    return bool(await conn.fetchval('''UPDATE bot_direct_search_jobs SET state='pending',
        retry_after=now()+make_interval(secs=>$3),updated_at=now()
        WHERE id=$1 AND account_id=$2 AND state='running' AND request_message_id IS NULL RETURNING id''',
        job_id,account,seconds))


async def defer_before_send(conn,account,job_id,seconds=300):
    """The transport callback was never entered, so no request was sent."""
    if type(seconds) is not int or not 1<=seconds<=86400: raise ValueError('invalid delay')
    return bool(await conn.fetchval('''UPDATE bot_direct_search_jobs SET state='pending',
        retry_after=now()+make_interval(secs=>$3),updated_at=now()
        WHERE id=$1 AND account_id=$2 AND state='sending' AND request_message_id IS NULL RETURNING id''',
        job_id,account,seconds))


async def before_callback(conn,account,job_id,message_id,digest):
    return bool(await conn.fetchval('''UPDATE bot_direct_search_jobs SET callback_inflight=true,updated_at=now()
        WHERE id=$1 AND account_id=$2 AND state='running' AND NOT callback_inflight
          AND cursor_message_id=$3 AND cursor_digest=$4 RETURNING id''',job_id,account,message_id,digest))


async def cancel_before_callback(conn,account,job_id,message_id,digest):
    """Clear an in-flight marker only when the callback was never invoked."""
    return bool(await conn.fetchval('''UPDATE bot_direct_search_jobs SET callback_inflight=false,updated_at=now()
        WHERE id=$1 AND account_id=$2 AND state='running' AND callback_inflight
          AND cursor_message_id=$3 AND cursor_digest=$4 RETURNING id''',job_id,account,message_id,digest))


async def save_page(conn,account,job_id,page):
    if not isinstance(page,dict): raise ValueError('invalid page')
    digest,mid,links=page.get('digest'),page.get('message_id'),page.get('links')
    number,total=page.get('page_number'),page.get('page_total')
    if (number is not None or total is not None) and (type(number) is not int or type(total) is not int or not 1<=number<=total<=1000):
        raise ValueError('invalid page number')
    if (not isinstance(digest,str) or not re.fullmatch('[0-9a-f]{64}',digest)
            or type(mid) is not int or not 0<mid<2**31 or not isinstance(links,list) or not 1<=len(links)<=200):
        raise ValueError('invalid page')
    async with conn.transaction():
        job=await conn.fetchrow('''SELECT j.bot_id,j.query,j.pages,j.callback_inflight FROM bot_direct_search_jobs j
            JOIN bot_direct_permissions p ON p.account_id=j.account_id AND p.bot_id=j.bot_id AND p.enabled AND p.adapter='sotv-v1'
            JOIN bot_index_bots b ON b.bot_id=j.bot_id AND b.verified AND b.health='live'
            JOIN bot_index_subscriptions sub ON sub.account_id=j.account_id AND sub.bot_id=j.bot_id
            WHERE j.id=$1 AND j.account_id=$2 AND j.state='running' AND j.request_message_id IS NOT NULL FOR UPDATE OF j''',job_id,account)
        if not job or (job['pages']>0 and not job['callback_inflight']): return False
        normal=lambda s:''.join(c.casefold() for c in s if c.isalnum())
        wanted=normal(job['query'])
        entries=[]
        for item in links:
            if not isinstance(item,dict): raise ValueError('invalid candidate')
            title,start=item.get('title'),item.get('start')
            if (item.get('bot_id')!=job['bot_id'] or not bot_links.safe_title(title)
                    or not isinstance(start,str) or not bot_links._START.fullmatch(start)):
                raise ValueError('invalid candidate')
            if wanted in normal(title): entries.append((account,job['bot_id'],start,title,mid))
        if not entries: return False
        inserted=await conn.fetchval('''INSERT INTO bot_direct_seen_pages(job_id,digest) VALUES($1,$2)
            ON CONFLICT(job_id,digest) DO NOTHING RETURNING 1''',job_id,digest)
        if not inserted: return False
        await conn.executemany('''INSERT INTO bot_direct_candidates(account_id,bot_id,start_payload,title,bot_message_id)
            VALUES($1,$2,$3,$4,$5) ON CONFLICT(account_id,bot_id,start_payload) DO UPDATE SET
            title=EXCLUDED.title,bot_message_id=EXCLUDED.bot_message_id,observed_at=now()''',entries)
        await conn.execute('''UPDATE bot_direct_search_jobs SET cursor_message_id=$3,cursor_digest=$4,pages=pages+1,
            cursor_page=$5,cursor_page_total=$6,callback_inflight=false,updated_at=now()
            WHERE id=$1 AND account_id=$2''',job_id,account,mid,digest,number,total)
        return True


async def save_reconciled_page(conn,account,job_id,page):
    """Save only the explicit next page of a previously uncertain callback."""
    if not isinstance(page,dict): raise ValueError('invalid page')
    async with conn.transaction():
        old=await conn.fetchrow('''SELECT cursor_message_id,cursor_digest,cursor_page,cursor_page_total
            FROM bot_direct_search_jobs WHERE id=$1 AND account_id=$2 AND state='running'
              AND callback_inflight AND request_message_id IS NOT NULL FOR UPDATE''',job_id,account)
        if not old or (type(old['cursor_message_id']) is not int or type(page.get('message_id')) is not int
                or page['message_id']<old['cursor_message_id']
                or type(old['cursor_page']) is not int or type(old['cursor_page_total']) is not int
                or page.get('page_number')!=old['cursor_page']+1
                or page.get('page_total')!=old['cursor_page_total']
                or page.get('digest')==old['cursor_digest']):
            return False
        return await save_page(conn,account,job_id,page)


async def finish(conn,account,job_id,complete=False,retry_seconds=None):
    if type(complete) is not bool or (retry_seconds is not None and
            (type(retry_seconds) is not int or not 1<=retry_seconds<=86400)):
        raise ValueError('invalid completion')
    return await conn.fetchval('''UPDATE bot_direct_search_jobs SET state=CASE
          WHEN state='sending' OR request_message_id IS NULL OR callback_inflight THEN 'ambiguous'
          WHEN $3 AND pages>0 THEN 'complete' ELSE 'partial' END,
        retry_after=CASE WHEN $4::integer IS NULL THEN NULL ELSE now()+make_interval(secs=>$4) END,updated_at=now()
        WHERE id=$1 AND account_id=$2 AND state IN ('running','sending') RETURNING state''',
        job_id,account,complete,retry_seconds)


async def recover_interrupted(conn,account):
    # A send or callback may have reached Telegram before the process died.
    # Never repeat either automatically when the result is ambiguous.
    await conn.execute('''UPDATE bot_direct_search_jobs SET state=CASE
          WHEN state='sending' OR callback_inflight OR request_message_id IS NULL THEN 'ambiguous' ELSE 'partial' END,
        updated_at=now() WHERE account_id=$1 AND state IN ('running','sending')''',account)
