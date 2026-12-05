"""Bounded, lease-coordinated scanning of subscribed public bot sources."""
import asyncio
import random
import time
import bot_scan_source
import bot_origin_rescan
import bot_work_client
import upload_budget

MAX_PAGES=5
MAX_UNREPORTED=2000
CONTINUE_SECONDS=300
DONE_SECONDS=24*3600
ERROR_SECONDS=3600


async def schedule(conn,account,chat,sender,seconds):
    await conn.execute('''INSERT INTO bot_index_scan_schedule(account_id,chat_id,sender_id,next_at)
        VALUES($1,$2,$3,now()+make_interval(secs=>$4)) ON CONFLICT(account_id,chat_id,sender_id)
        DO UPDATE SET next_at=EXCLUDED.next_at''',account,chat,sender,seconds)


async def backlog_full(conn):
    backlog=await conn.fetchval('''SELECT count(*) FROM (
        SELECT 1 FROM bot_index_origins o
        JOIN bot_index_resources r ON r.bot_id=o.bot_id AND r.start_payload=o.start_payload AND r.health<>'dead'
        JOIN bot_index_bots b ON b.bot_id=o.bot_id AND b.verified AND b.health='live' AND b.verification_scope='central'
        JOIN bot_index_public_sources s ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id AND s.source_scope='central'
        WHERE o.central_reported_at IS NULL LIMIT $1) x''',MAX_UNREPORTED)
    if backlog<MAX_UNREPORTED:
        backlog+=await conn.fetchval('''SELECT count(*) FROM (
            SELECT 1 FROM bot_index_pending_links p WHERE p.central_reported_at IS NULL
              AND EXISTS(SELECT 1 FROM bot_index_public_sources s JOIN bot_index_bots b
                ON b.bot_id=s.bot_id AND b.verified AND b.health='live' AND b.verification_scope='central'
                WHERE s.chat_id=p.chat_id AND s.sender_id=p.sender_id AND s.source_scope='central')
            LIMIT $1) x''',MAX_UNREPORTED-backlog)
    return backlog>=MAX_UNREPORTED


async def source_has_unacknowledged(conn,chat,sender):
    """Do not call a public snapshot complete while its evidence is still local.

    Include deferred retries: backoff is not a durable centre acknowledgement.
    Pending source aliases are shared by all bots from the same public sender.
    """
    return bool(await conn.fetchval('''SELECT EXISTS(
        SELECT 1 FROM bot_index_origins o
        JOIN bot_index_resources r ON r.bot_id=o.bot_id AND r.start_payload=o.start_payload AND r.health<>'dead'
        JOIN bot_index_bots b ON b.bot_id=o.bot_id AND b.verified AND b.health='live' AND b.verification_scope='central'
        JOIN bot_index_public_sources s ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id AND s.source_scope='central'
        WHERE o.chat_id=$1 AND o.sender_id=$2 AND o.central_reported_at IS NULL
    ) OR EXISTS(
        SELECT 1 FROM bot_index_pending_links p
        WHERE p.chat_id=$1 AND p.sender_id=$2 AND p.central_reported_at IS NULL
          AND EXISTS(SELECT 1 FROM bot_index_public_sources s JOIN bot_index_bots b
            ON b.bot_id=s.bot_id AND b.verified AND b.health='live' AND b.verification_scope='central'
            WHERE s.chat_id=p.chat_id AND s.sender_id=p.sender_id AND s.source_scope='central')
    )''',chat,sender))


async def run_once(pool,client,limited_call,post,limit,account,scan=bot_scan_source.scan_one,coordination=True):
    if type(account) is not int or not 0<account<2**63: raise ValueError('invalid account')
    async with pool.acquire() as conn:
        uuid=await conn.fetchval("SELECT value FROM config WHERE key='instance_uuid'")
        if not uuid: return 'not-ready'
        busy=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM downloads WHERE status IN ('pending','downloading'))
          OR EXISTS(SELECT 1 FROM bot_media_requests WHERE state='running' OR download_state='downloading')
          OR EXISTS(SELECT 1 FROM bot_direct_search_jobs WHERE state IN ('running','sending'))
          OR EXISTS(SELECT 1 FROM bot_direct_harvest_jobs WHERE state='running')''')
        if not busy and await conn.fetchval("SELECT to_regclass('debrid_jobs') IS NOT NULL"):
            busy=await conn.fetchval("SELECT EXISTS(SELECT 1 FROM debrid_jobs WHERE state='downloading')")
        if busy:return 'busy'
        source=await conn.fetchrow('''SELECT s.bot_id,s.chat_id,s.sender_id,s.source_scope FROM bot_index_public_sources s
            JOIN bot_index_bots b ON b.bot_id=s.bot_id AND b.verified AND b.health='live'
            JOIN bot_index_subscriptions sub ON sub.bot_id=s.bot_id AND sub.account_id=$1
            JOIN bot_account_dialogs d ON d.account_id=sub.account_id AND d.bot_id=sub.bot_id
            LEFT JOIN bot_index_scan_schedule q ON q.account_id=$1 AND q.chat_id=s.chat_id AND q.sender_id=s.sender_id
            LEFT JOIN bot_index_jobs j ON j.account_id=$1 AND j.chat_id=s.chat_id AND j.sender_id=s.sender_id
            WHERE q.next_at IS NULL OR q.next_at<=now() OR (
              (s.source_scope='local' OR NOT $2::boolean) AND j.status='partial' AND j.window_seen>0
              AND j.boundary_second>0 AND j.boundary_second<2147483647 AND
              (j.window_max_date=0 OR j.boundary_second+1<j.window_max_date)
              AND (j.initial_count IS NULL OR j.seen<j.initial_count)
              AND j.updated_at<=now()-interval '5 minutes')
            ORDER BY q.next_at NULLS FIRST,s.bot_id,s.chat_id,s.sender_id LIMIT 1''',account,coordination)
    if not source: return 'idle'
    if coordination and source['source_scope']!='local':
        async with pool.acquire() as conn:
            if await backlog_full(conn): return 'backlog'
    bot,chat,sender=source['bot_id'],source['chat_id'],source['sender_id']
    lease=None
    try:
        local_source=source['source_scope']=='local' or not coordination
        if not local_source:
            lease=await bot_work_client.claim(pool,post,limit,uuid,bot,chat,sender)
            if not lease:
                async with pool.acquire() as conn: await schedule(conn,account,chat,sender,DONE_SECONDS+random.randint(0,3600))
                return 'busy'
        async with pool.acquire() as conn:
            await bot_origin_rescan.ensure_schema(conn)
            await bot_origin_rescan.prepare(conn,account,bot,chat,sender)
            # A completed snapshot is retained until its watermark is durable.
            await conn.execute('''DELETE FROM bot_index_jobs j WHERE j.account_id=$1 AND j.chat_id=$2 AND j.sender_id=$3
                AND j.status='complete' AND EXISTS(SELECT 1 FROM bot_index_scan_watermarks w WHERE w.account_id=j.account_id
                    AND w.chat_id=j.chat_id AND w.sender_id=j.sender_id AND w.upper_id>=j.upper_id)''',account,chat,sender)
        outcome='running'
        for _ in range(MAX_PAGES):
            if lease and time.time()+180>=lease.expires:
                lease=await bot_work_client.renew(pool,post,limit,uuid,lease)
                if not lease: return 'lost-lease'
            # Telegram rate limiting can park a background call for hours;
            # never let it outlive the central lease unnoticed.
            outcome=await asyncio.wait_for(scan(pool,client,limited_call,account,bot,chat,sender),timeout=120)
            if outcome!='running': break
            if not local_source:
                async with pool.acquire() as conn:
                    if await backlog_full(conn): break
        if outcome in ('complete','empty','partial'):
            reported_outcome = 'partial' if outcome == 'partial' else 'complete'
            if lease and reported_outcome == 'complete':
                async with pool.acquire() as conn:
                    if await source_has_unacknowledged(conn,chat,sender):
                        reported_outcome = 'partial'
            if lease and not await bot_work_client.finish(pool,post,limit,uuid,lease,reported_outcome):
                return 'lost-lease'
            lease=None
            delay=DONE_SECONDS if outcome!='partial' else ERROR_SECONDS
        else:
            delay=CONTINUE_SECONDS
        async with pool.acquire() as conn: await schedule(conn,account,chat,sender,delay)
        return outcome
    except upload_budget.Exhausted:
        raise
    except Exception:
        async with pool.acquire() as conn: await schedule(conn,account,chat,sender,ERROR_SECONDS)
        raise
    finally:
        if lease:
            try: await bot_work_client.release(pool,post,limit,uuid,lease)
            except Exception: pass


async def worker(pool,client,limited_call,post,limit,account,log,coordination=True):
    await asyncio.sleep(random.uniform(60,180))
    while True:
        try:
            async with pool.acquire() as conn:
                raw=await conn.fetchval("SELECT value FROM config WHERE key='bot_scan_retry_after'")
            try: retry=int(raw or 0)
            except (TypeError,ValueError): retry=0
            now=time.time()
            if now<retry<=now+DONE_SECONDS+3600:
                await asyncio.sleep(retry-now); continue
            outcome=await run_once(pool,client,limited_call,post,limit,account,coordination=coordination)
            async with pool.acquire() as conn:
                await conn.execute("DELETE FROM config WHERE key='bot_scan_retry_after'")
            # A finished source must not delay every other subscribed source
            # for an hour. Per-source scheduling still prevents rescanning it.
            # Idle only means no source is due at this instant; a scheduled
            # retry or a new subscription may become eligible minutes later.
            active=outcome in ('running','complete','empty','partial','busy','idle','not-ready')
            await asyncio.sleep(CONTINUE_SECONDS if active else ERROR_SECONDS+random.uniform(0,300))
        except upload_budget.Exhausted: await asyncio.sleep(ERROR_SECONDS)
        except Exception as e:
            log.info('[bot-scan] deferred: %s',str(e)[:160])
            # A transient failure in one source must not pause every source
            # for a day. MTProto method-specific FloodWait limits remain in
            # force independently; the failed source also has its own delay.
            delay=ERROR_SECONDS+random.uniform(0,300)
            try:
                async with pool.acquire() as conn:
                    await conn.execute('''INSERT INTO config(key,value) VALUES('bot_scan_retry_after',$1)
                        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(int(time.time()+delay)))
            except Exception: pass
            await asyncio.sleep(delay)
