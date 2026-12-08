"""Private, account-scoped on-demand bot media requests."""
import asyncio
import os
import re
import uuid
import logging
import random
import bot_media
import parser
import bot_arr
import bot_direct_local

SCHEMA='''
CREATE TABLE IF NOT EXISTS bot_media_requests (
    id BIGSERIAL PRIMARY KEY, account_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
    start_payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending'
      CHECK(state IN ('pending','running','ready','skipped')),
    reply_message_id BIGINT, file_name TEXT, file_size BIGINT, mime_type TEXT, file_unique_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(account_id,bot_id,start_payload)
);
CREATE INDEX IF NOT EXISTS bot_media_requests_pending ON bot_media_requests(id) WHERE state='pending';
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS download_state TEXT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS local_path TEXT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS download_updated_at TIMESTAMPTZ;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS download_retry_after TIMESTAMPTZ;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS download_wanted_at TIMESTAMPTZ;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS local_accessed_at TIMESTAMPTZ;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS source_title TEXT NOT NULL DEFAULT '';
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS source_audience TEXT NOT NULL DEFAULT 'sfw';
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS auto_index BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verification_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verification_retry_after TIMESTAMPTZ;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verification_request_id BIGINT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verification_sent_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS bot_media_requests_verification_request
 ON bot_media_requests(account_id,bot_id,verification_request_id) WHERE verification_request_id IS NOT NULL;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS release_guid TEXT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS release_category TEXT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS release_season INTEGER;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS release_episode INTEGER;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS release_year INTEGER;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS release_quality TEXT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS media_verified_at TIMESTAMPTZ;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verified_bot_generation BIGINT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verified_source_generation BIGINT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verified_chat_id BIGINT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verified_sender_id BIGINT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verified_message_id BIGINT;
CREATE UNIQUE INDEX IF NOT EXISTS bot_media_requests_release_guid ON bot_media_requests(release_guid) WHERE release_guid IS NOT NULL;
CREATE TABLE IF NOT EXISTS bot_verified_media_outbox (
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,start_payload TEXT NOT NULL,
 file_unique_id TEXT NOT NULL,file_size BIGINT,mime_type TEXT,verified_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(account_id,bot_id,start_payload)
);
CREATE TABLE IF NOT EXISTS bot_media_bot_backoff (
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,consecutive_failures INTEGER NOT NULL DEFAULT 0,
 retry_after TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(account_id,bot_id)
);
ALTER TABLE bot_media_bot_backoff ADD COLUMN IF NOT EXISTS note TEXT;
-- What bots answer when they do not simply send the file, counted for each bot and kind of
-- answer. Kept on this machine only: it shows which behaviours are worth supporting next.
CREATE TABLE IF NOT EXISTS bot_answer_kinds (
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,kind TEXT NOT NULL,seen INTEGER NOT NULL DEFAULT 0,
 messages INTEGER NOT NULL DEFAULT 0,buttons INTEGER NOT NULL DEFAULT 0,links INTEGER NOT NULL DEFAULT 0,
 sample TEXT NOT NULL DEFAULT '',first_at TIMESTAMPTZ NOT NULL DEFAULT now(),last_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(account_id,bot_id,kind)
);
ALTER TABLE bot_verified_media_outbox ADD COLUMN IF NOT EXISTS retry_after TIMESTAMPTZ;
ALTER TABLE bot_verified_media_outbox ADD COLUMN IF NOT EXISTS chat_id BIGINT;
ALTER TABLE bot_verified_media_outbox ADD COLUMN IF NOT EXISTS sender_id BIGINT;
ALTER TABLE bot_verified_media_outbox ADD COLUMN IF NOT EXISTS message_id BIGINT;
ALTER TABLE bot_verified_media_outbox ADD COLUMN IF NOT EXISTS bot_generation BIGINT;
ALTER TABLE bot_verified_media_outbox ADD COLUMN IF NOT EXISTS source_generation BIGINT;
'''


def _text(value,limit):
    if not isinstance(value,str) or '\x00' in value: return None
    try: value.encode('utf-8')
    except UnicodeError: return None
    return value[:limit] or None


_GATE=re.compile('订阅|訂閱|关注|關注|加入|subscribe|join',re.I)


def gate(trace):
    """What the bot said when it answered a request with a demand instead of a file, or None."""
    if len(trace)<2 or trace[-1]!='timeout' or not trace[-2].startswith('bot_answered_without_file '): return None
    text=trace[-2].partition(' text=')[2].strip()
    return text[:120] if text and _GATE.search(text) else None


async def observe_late_reply(pool,account,message):
    """Wake an exact saved request when its bot sends a late media reply."""
    chat=getattr(message,'chat',None);bot=getattr(chat,'id',None)
    sender=getattr(getattr(message,'from_user',None),'id',None)
    reply=bot_media._reply_id(message);mid=getattr(message,'id',None)
    if (type(account) is not int or account<=0 or type(bot) is not int or bot<=0 or sender!=bot or
        getattr(getattr(chat,'type',None),'name',None)!='BOT' or getattr(message,'outgoing',False) or
        type(reply) is not int or not 0<reply<2**31 or type(mid) is not int or not reply<mid<2**31 or
        bot_media._media(message) is None):
        return False
    async with pool.acquire() as conn:
        return bool(await conn.fetchval('''UPDATE bot_media_requests r SET verification_retry_after=now()
            WHERE r.account_id=$1 AND r.bot_id=$2 AND r.verification_request_id=$3
              AND r.verification_sent_at>now()-interval '24 hours' AND r.state='skipped' AND r.auto_index
              AND (SELECT count(*) FROM bot_media_requests same WHERE same.account_id=$1 AND same.bot_id=$2
                   AND same.verification_request_id=$3 AND same.verification_sent_at>now()-interval '24 hours')=1
              AND EXISTS(SELECT 1 FROM bot_index_bots b JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id
                WHERE b.bot_id=r.bot_id AND b.verified AND b.health='live' AND s.account_id=r.account_id)
            RETURNING r.id''',account,bot,reply))


async def ensure_schema(conn):
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',825013746631)
        await conn.execute(SCHEMA)
        await bot_direct_local.ensure_schema(conn)
        await bot_arr.ensure_schema(conn)
        if bot_direct_local.mirror_candidate_sql('r')!='false':
            import bot_resource_mirror
            await bot_resource_mirror.ensure_schema(conn)
        await conn.execute('''INSERT INTO bot_media_bot_backoff(account_id,bot_id,consecutive_failures,retry_after)
            SELECT account_id,bot_id,count(*)::integer,now()+interval '1 hour' FROM bot_media_requests
            WHERE auto_index AND state='skipped' AND verification_attempts>0 AND updated_at>now()-interval '1 hour'
            GROUP BY account_id,bot_id HAVING count(*)>=3 ON CONFLICT(account_id,bot_id) DO NOTHING''')


async def enqueue(conn,account,bot,start):
    if (type(account) is not int or not 0<account<2**63 or type(bot) is not int or not 0<bot<2**63
            or not isinstance(start,str) or not bot_media._START.fullmatch(start)):
        raise ValueError('invalid bot media request')
    return await conn.fetchval('''INSERT INTO bot_media_requests(account_id,bot_id,start_payload)
        SELECT $1,$2,$3 FROM bot_index_bots b JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id
        WHERE b.bot_id=$2 AND s.account_id=$1 AND b.verified AND b.health='live'
        ON CONFLICT(account_id,bot_id,start_payload) DO UPDATE SET
          state=CASE WHEN bot_media_requests.state='skipped' THEN 'pending' ELSE bot_media_requests.state END,
          auto_index=false,
          updated_at=now() RETURNING id''',account,bot,start)


async def queue_index_candidate(conn,account):
    """Queue one locally observed public link for account-local verification."""
    if type(account) is not int or not 0<account<2**63: raise ValueError('invalid account')
    # An edited bot reply can change the title for an existing payload.  Hide
    # the old verification until the new title has been checked locally.
    changed=await conn.fetchval(f'''UPDATE bot_media_requests q
        SET source_title=d.title,state='pending',auto_index=true,updated_at=now()
        FROM bot_direct_candidates d WHERE q.id=(SELECT old.id FROM bot_media_requests old
          JOIN bot_direct_candidates latest ON latest.account_id=old.account_id
            AND latest.bot_id=old.bot_id AND latest.start_payload=old.start_payload
          WHERE old.account_id=$1 AND old.direct_origin AND old.state IN ('ready','skipped')
            AND old.source_title IS DISTINCT FROM latest.title
            AND old.updated_at<now()-interval '1 hour'
            AND COALESCE(old.download_state,'') NOT IN ('pending','downloading')
            AND {bot_direct_local.candidate_sql('old',False,False)}
            AND NOT EXISTS(SELECT 1 FROM bot_media_bot_backoff z WHERE z.account_id=old.account_id
              AND z.bot_id=old.bot_id AND z.retry_after>now())
          ORDER BY old.updated_at LIMIT 1)
        AND d.account_id=q.account_id AND d.bot_id=q.bot_id AND d.start_payload=q.start_payload
        AND {bot_direct_local.candidate_sql('q',False,False)} RETURNING q.id''',account)
    if changed: return changed
    retry=await conn.fetchval(f'''UPDATE bot_media_requests SET state='pending',updated_at=now()
        WHERE id=(SELECT q.id FROM bot_media_requests q JOIN bot_index_subscriptions s
          ON s.account_id=q.account_id AND s.bot_id=q.bot_id JOIN bot_index_bots b
          ON b.bot_id=q.bot_id AND b.verified AND b.health='live'
          WHERE q.account_id=$1 AND q.auto_index AND q.state='skipped'
            AND (q.verification_attempts<2 OR q.verification_sent_at>now()-interval '24 hours'
                 OR q.updated_at<now()-interval '7 days')
            AND NOT EXISTS(SELECT 1 FROM bot_media_bot_backoff z WHERE z.account_id=q.account_id
              AND z.bot_id=q.bot_id AND z.retry_after>now())
            AND (EXISTS(SELECT 1 FROM bot_index_resources r JOIN bot_index_origins o
              ON o.bot_id=r.bot_id AND o.start_payload=r.start_payload
              JOIN bot_index_public_sources p ON p.bot_id=o.bot_id AND p.chat_id=o.chat_id AND p.sender_id=o.sender_id
              WHERE r.bot_id=q.bot_id AND r.start_payload=q.start_payload AND r.health<>'dead') OR {bot_direct_local.candidate_sql('q',False)})
            AND COALESCE(q.verification_retry_after,q.updated_at+interval '1 hour')<=now()
          ORDER BY COALESCE(q.verification_retry_after,q.updated_at+interval '1 hour') LIMIT 1)
        RETURNING id''',account)
    if retry: return retry
    refresh=await conn.fetchval(f'''UPDATE bot_media_requests SET state='pending',auto_index=true,updated_at=now()
        WHERE id=(SELECT q.id FROM bot_media_requests q JOIN bot_index_subscriptions s
          ON s.account_id=q.account_id AND s.bot_id=q.bot_id JOIN bot_index_bots b
          ON b.bot_id=q.bot_id AND b.verified AND b.health='live'
          WHERE q.account_id=$1 AND q.state='ready' AND (q.media_verified_at<now()-interval '30 days'
            OR b.health_generation IS DISTINCT FROM q.verified_bot_generation
            OR (NOT q.direct_origin AND NOT EXISTS(SELECT 1 FROM bot_index_public_sources current_source
                WHERE current_source.bot_id=q.bot_id AND current_source.chat_id=q.verified_chat_id
                  AND current_source.sender_id=q.verified_sender_id
                  AND current_source.source_generation=q.verified_source_generation)))
            AND NOT EXISTS(SELECT 1 FROM bot_media_bot_backoff z WHERE z.account_id=q.account_id
              AND z.bot_id=q.bot_id AND z.retry_after>now())
            AND COALESCE(q.download_state,'') NOT IN ('pending','downloading')
            AND (EXISTS(SELECT 1 FROM bot_index_resources r JOIN bot_index_origins o
              ON o.bot_id=r.bot_id AND o.start_payload=r.start_payload JOIN bot_index_public_sources p
              ON p.bot_id=o.bot_id AND p.chat_id=o.chat_id AND p.sender_id=o.sender_id
              WHERE r.bot_id=q.bot_id AND r.start_payload=q.start_payload AND r.health<>'dead') OR {bot_direct_local.candidate_sql('q',False)})
          ORDER BY q.media_verified_at LIMIT 1) RETURNING id''',account)
    if refresh: return refresh
    direct=await conn.fetchval('''INSERT INTO bot_media_requests(account_id,bot_id,start_payload,source_title,auto_index,direct_origin)
        SELECT $1,d.bot_id,d.start_payload,d.title,true,true FROM bot_direct_candidates d
        JOIN bot_direct_permissions p ON p.account_id=d.account_id AND p.bot_id=d.bot_id AND p.enabled AND p.adapter='sotv-v1'
        JOIN bot_index_bots b ON b.bot_id=d.bot_id AND b.verified AND b.health='live'
        JOIN bot_index_subscriptions s ON s.account_id=d.account_id AND s.bot_id=d.bot_id
        WHERE d.account_id=$1
          AND EXISTS(SELECT 1 FROM bot_index_bot_aliases a WHERE a.bot_id=d.bot_id AND a.alias='sotv')
          AND EXISTS(SELECT 1 FROM bot_index_public_sources ps WHERE ps.bot_id=d.bot_id)
          AND EXISTS(SELECT 1 FROM bot_media_requests prior WHERE prior.account_id=$1 AND prior.bot_id=d.bot_id
            AND prior.state='ready' AND prior.file_unique_id IS NOT NULL AND prior.media_verified_at>now()-interval '45 days'
            AND prior.verified_bot_generation=b.health_generation)
          AND NOT EXISTS(SELECT 1 FROM bot_index_origins o JOIN bot_index_public_sources ps
            ON ps.bot_id=o.bot_id AND ps.chat_id=o.chat_id AND ps.sender_id=o.sender_id
            WHERE o.bot_id=d.bot_id AND o.start_payload=d.start_payload)
          AND NOT EXISTS(SELECT 1 FROM bot_media_bot_backoff z WHERE z.account_id=$1 AND z.bot_id=d.bot_id AND z.retry_after>now())
          AND NOT EXISTS(SELECT 1 FROM bot_media_requests old WHERE old.account_id=$1 AND old.bot_id=d.bot_id
            AND old.start_payload=d.start_payload)
        ORDER BY (d.title ~ ' [0-9]{1,3} 电视剧[[:space:]]*$') DESC,
          d.observed_at DESC,d.bot_id,d.start_payload LIMIT 1
        ON CONFLICT(account_id,bot_id,start_payload) DO NOTHING RETURNING id''',account)
    if direct: return direct
    return await conn.fetchval('''WITH eligible_origins AS MATERIALIZED (
        SELECT DISTINCT o.bot_id,o.start_payload FROM bot_index_origins o
        JOIN bot_index_public_sources s ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id
        JOIN bot_index_subscriptions eligible_sub ON eligible_sub.account_id=$1 AND eligible_sub.bot_id=o.bot_id
        JOIN bot_index_bots eligible_bot ON eligible_bot.bot_id=o.bot_id AND eligible_bot.verified AND eligible_bot.health='live'
        WHERE NOT EXISTS(SELECT 1 FROM bot_media_bot_backoff z WHERE z.account_id=$1
          AND z.bot_id=o.bot_id AND z.retry_after>now())
        ), requested AS MATERIALIZED (
          SELECT bot_id,start_payload FROM bot_direct_candidates WHERE account_id=$1
        )
        INSERT INTO bot_media_requests(account_id,bot_id,start_payload,source_title,auto_index)
        SELECT $1,r.bot_id,r.start_payload,r.title,true FROM bot_index_resources r
        JOIN bot_index_bots b ON b.bot_id=r.bot_id AND b.verified AND b.health='live'
        JOIN bot_index_subscriptions sub ON sub.account_id=$1 AND sub.bot_id=r.bot_id
        JOIN eligible_origins origin ON origin.bot_id=r.bot_id AND origin.start_payload=r.start_payload
        LEFT JOIN requested d ON d.bot_id=r.bot_id AND d.start_payload=r.start_payload
        WHERE r.health<>'dead'
        AND NOT EXISTS (SELECT 1 FROM bot_media_requests q
          WHERE q.account_id=$1 AND q.bot_id=r.bot_id AND q.start_payload=r.start_payload)
        -- Spread unrequested candidates across the observed link space so
        -- one imported batch or token format cannot monopolize every attempt.
        -- This is deterministic scheduling, not a security hash.
        ORDER BY (d.bot_id IS NOT NULL) DESC,
          md5($1::text || ':' || r.bot_id::text || ':' || r.start_payload),r.bot_id,r.start_payload LIMIT 1
        ON CONFLICT(account_id,bot_id,start_payload) DO NOTHING RETURNING id''',account)


async def runnable_count(conn,account):
    return await conn.fetchval('''SELECT count(*) FROM bot_media_requests r
        WHERE r.account_id=$1 AND (r.state='running' OR (r.state='pending'
          AND NOT EXISTS(SELECT 1 FROM bot_media_bot_backoff z
            WHERE z.account_id=r.account_id AND z.bot_id=r.bot_id AND z.retry_after>now())))''',account)


async def index_worker(pool,account,log):
    """Bound unsolicited bot requests; failed replies stay private and skipped."""
    await asyncio.sleep(120)
    while True:
        try:
            async with pool.acquire() as conn:
                pending=await runnable_count(conn,account)
                busy=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM downloads WHERE status IN ('pending','downloading'))
                    OR EXISTS(SELECT 1 FROM bot_media_requests WHERE account_id=$1 AND download_state IN ('pending','downloading'))
                    OR EXISTS(SELECT 1 FROM messages WHERE fetch_wanted_at>now()-interval '2 minutes')''',account)
                if not pending and not busy:
                    await queue_index_candidate(conn,account)
        except Exception as e:
            log.info('[bot-media-index] deferred: %s',str(e)[:160])
        await asyncio.sleep(300+random.uniform(0,60))


async def run_once(pool,client,limited_call,account,resolve=bot_media.resolve):
    if type(account) is not int or not 0<account<2**63: raise ValueError('invalid account')
    async with pool.acquire() as conn:
        async with conn.transaction():
            row=await conn.fetchrow(f'''SELECT r.id,r.bot_id,r.start_payload,r.source_title,r.auto_index,b.username,
                CASE WHEN r.verification_sent_at>now()-interval '24 hours' THEN r.verification_request_id END AS prior_request_id
                FROM bot_media_requests r
                JOIN bot_index_bots b ON b.bot_id=r.bot_id AND b.verified AND b.health='live'
                JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id AND s.account_id=r.account_id
                WHERE r.account_id=$1 AND r.state='pending' AND
                  ({bot_direct_local.public_candidate_sql('r')} OR {bot_direct_local.candidate_sql('r',False)})
                  AND (NOT r.download_persistent OR r.verification_retry_after IS NULL OR r.verification_retry_after<=now())
                  AND NOT EXISTS(SELECT 1 FROM bot_media_bot_backoff z
                    WHERE z.account_id=r.account_id AND z.bot_id=r.bot_id AND z.retry_after>now())
                ORDER BY r.id LIMIT 1 FOR UPDATE OF r SKIP LOCKED''',account)
            if not row:
                await conn.execute(f'''UPDATE bot_media_requests r SET state='skipped',updated_at=now(),
                    verification_retry_after=now()+interval '10 minutes'
                    WHERE r.account_id=$1 AND r.state='pending' AND NOT EXISTS(SELECT 1 FROM bot_index_bots b
                        JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id WHERE b.bot_id=r.bot_id
                          AND b.verified AND b.health='live' AND s.account_id=r.account_id)
                       OR r.account_id=$1 AND r.state='pending' AND NOT
                         ({bot_direct_local.public_candidate_sql('r')} OR {bot_direct_local.candidate_sql('r',False)})''',account)
                return False
            await conn.execute("UPDATE bot_media_requests SET state='running',updated_at=now() WHERE id=$1",row['id'])
    trace=[]; shapes=[]
    try:
        args={'expected_title':row['source_title']}
        if resolve is bot_media.resolve:
            args['trace']=trace.append
            args['auto_subscribe']=os.environ.get('TGARR_BOT_AUTO_SUBSCRIBE','1')!='0'
            args['observe']=shapes.append
            args['background']=row['auto_index']
            if row['auto_index']:
                args['timeout']=30
                args['prior_request_id']=row['prior_request_id']
                async def remember_sent(request_id):
                    async with pool.acquire() as conn:
                        await conn.execute('''UPDATE bot_media_requests SET verification_request_id=$2,
                            verification_sent_at=now() WHERE id=$1 AND state='running' ''',row['id'],request_id)
                args['on_sent']=remember_sent
        message=await resolve(client,limited_call,account,row['bot_id'],row['username'],row['start_payload'],**args)
    except Exception:
        message=None
    media=bot_media._media(message) if message else None
    if shapes:
        try:
            shape=shapes[-1]
            async with pool.acquire() as conn:
                await conn.execute('''INSERT INTO bot_answer_kinds(account_id,bot_id,kind,seen,messages,buttons,links,sample)
                    VALUES($1,$2,$3,1,$4,$5,$6,$7) ON CONFLICT(account_id,bot_id,kind) DO UPDATE SET seen=bot_answer_kinds.seen+1,
                      messages=$4,buttons=$5,links=$6,sample=$7,last_at=now()''',account,row['bot_id'],shape['kind'],
                    shape['messages'],shape['buttons'],shape['links'],shape['sample'])
        except Exception: pass
    mid=getattr(message,'id',None) if message else None
    if type(mid) is not int or not 0<mid<2**31: media=None
    if not media and trace:
        logging.getLogger('tgarr').info('[bot-media-verify] outcome=%s%s',trace[-1][:60],
            ' ('+trace[-2][:160]+')' if trace[-1]=='timeout' and len(trace)>1 else '')
    if media:
        file_name=_text(getattr(media,'file_name',None),500)
        file_size=getattr(media,'file_size',None)
        if type(file_size) is not int or not 0<=file_size<2**63: file_size=None
        mime=_text(getattr(media,'mime_type',None),100)
        unique=_text(getattr(media,'file_unique_id',None),500)
        if unique and not re.fullmatch('[A-Za-z0-9_-]{12,32}',unique): unique=None
        parsed=parser.parse_filename(file_name or row['source_title'])
        if parsed.get('type') not in ('movie','tv'):
            alternative=parser.parse_filename(row['source_title'])
            if alternative.get('type') in ('movie','tv'): parsed=alternative
            else: parsed=bot_media.tv_metadata(row['source_title']) or parsed
        # bots name their files "22.mp4": the frame size Telegram reports for the video is what says
        # how good the file is, and it is taken when the name says nothing
        seen=parser.quality_from_dims(getattr(media,'width',None),getattr(media,'height',None))
        if seen and not parsed.get('quality'): parsed=dict(parsed,quality=seen)
    async with pool.acquire() as conn, conn.transaction():
        if not media:
            # A local quota, FloodWait, or another active conversation is not
            # evidence that the bot failed. Keep the candidate for retry, but
            # do not let local deferrals poison this bot's failure counter.
            outcome=trace[-1] if trace else ''
            # the bot asked to subscribe first and tgarr has just done so: the link is asked for again shortly
            if outcome.startswith('subscribed '):
                logging.getLogger('tgarr').info('[bot-media] the bot asked to subscribe first; %s, the link is asked for again in 5 minutes',outcome)
            deferred=(outcome in ('recent_outgoing','missing_outgoing_date','intervening_outgoing','awaiting_reply') or
                      outcome.startswith('subscribed ') or
                      # one request a minute goes to bots: a link whose turn has not come waited past
                      # its five seconds here. That is this machine's own pace, not the bot failing.
                      outcome.startswith('exception_TimeoutError') or
                      outcome.startswith('exception_DailyBudgetExhausted') or
                      outcome.startswith('exception_FloodWait'))
            await conn.execute('''UPDATE bot_media_requests r SET
                state=CASE WHEN $3 AND r.download_persistent AND EXISTS(SELECT 1 FROM bot_arr_jobs j
                    WHERE j.request_id=r.id AND j.state='pending') THEN 'pending' ELSE 'skipped' END,updated_at=now(),
                verification_attempts=verification_attempts+$2::integer,
                verification_retry_after=CASE WHEN $4 THEN date_trunc('day',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'+interval '1 day 1 minute'
                  WHEN $3 THEN now()+interval '5 minutes' ELSE
                  now()+make_interval(secs=>LEAST(604800,3600*power(2,LEAST(verification_attempts,7))::integer)) END
                WHERE id=$1 AND state='running' ''',row['id'],0 if deferred else 1,deferred,
                # today's requests to bots are used up: nothing can change before the day turns (UTC),
                # and trying each waiting link every few minutes only filled the log
                outcome=='exception_DailyBudgetExhausted')
            asks=gate(trace)
            if asks:
                # The bot wants something of the person first (subscribe to a channel, as a rule).
                # Asking it again for each link only spends requests: it is left alone for six
                # hours, and what it said is kept to be shown beside the bot.
                await conn.execute('''INSERT INTO bot_media_bot_backoff(account_id,bot_id,consecutive_failures,retry_after,note)
                    VALUES($1,$2,1,now()+interval '6 hours',$3) ON CONFLICT(account_id,bot_id) DO UPDATE SET
                      retry_after=now()+interval '6 hours',note=$3''',account,row['bot_id'],asks)
                logging.getLogger('tgarr').info('[bot-media] the bot asks for something first and is left alone for 6 hours: %s',asks)
            elif row['auto_index'] and not deferred:
                await conn.execute('''INSERT INTO bot_media_bot_backoff(account_id,bot_id,consecutive_failures,retry_after)
                    VALUES($1,$2,1,now()) ON CONFLICT(account_id,bot_id) DO UPDATE SET
                      consecutive_failures=bot_media_bot_backoff.consecutive_failures+1,
                      retry_after=CASE WHEN bot_media_bot_backoff.consecutive_failures+1<3 THEN now()
                        ELSE now()+make_interval(secs=>LEAST(86400,3600*power(2,LEAST(bot_media_bot_backoff.consecutive_failures-2,5))::integer)) END''',
                    account,row['bot_id'])
        else:
            updated=await conn.fetchval(f'''UPDATE bot_media_requests r SET state='ready',reply_message_id=$2,file_name=$3,
                file_size=$4,mime_type=$5,file_unique_id=$6,updated_at=now(),
                download_state=CASE WHEN r.file_unique_id IS DISTINCT FROM $6 AND NOT
                    (r.file_unique_id IS NULL AND r.download_persistent AND r.download_state='pending')
                    THEN NULL ELSE r.download_state END,
                local_path=CASE WHEN r.file_unique_id IS DISTINCT FROM $6 THEN NULL ELSE r.local_path END,
                release_guid=CASE WHEN r.file_unique_id IS NOT NULL AND r.file_unique_id IS DISTINCT FROM $6
                                  THEN $7 ELSE COALESCE(release_guid,$7) END,
                release_category=COALESCE($8,r.release_category),
                release_season=CASE WHEN $8::text IS NULL THEN r.release_season ELSE $9 END,
                release_episode=CASE WHEN $8::text IS NULL THEN r.release_episode ELSE $10 END,
                release_year=CASE WHEN $8::text IS NULL THEN r.release_year ELSE COALESCE($11,r.release_year) END,
                release_quality=$12,media_verified_at=now()
                WHERE r.id=$1 AND r.state='running' AND EXISTS(SELECT 1 FROM bot_index_bots b
                    JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id
                    WHERE b.bot_id=r.bot_id AND b.verified AND b.health='live' AND s.account_id=r.account_id)
                  AND ({bot_direct_local.public_candidate_sql('r')} OR {bot_direct_local.candidate_sql('r',False)})
                RETURNING r.id''',
                row['id'],mid,file_name,file_size,mime,unique,str(uuid.uuid4()),
                parsed.get('type') if parsed.get('type') in ('movie','tv') else None,
                parsed.get('season'),parsed.get('episode'),parsed.get('year'),_text(parsed.get('quality'),20))
            if not updated:
                await conn.execute("UPDATE bot_media_requests SET state='skipped',updated_at=now() WHERE id=$1 AND state='running'",row['id'])
            elif unique:
                await conn.execute('DELETE FROM bot_media_bot_backoff WHERE account_id=$1 AND bot_id=$2',account,row['bot_id'])
                await conn.execute('''INSERT INTO bot_verified_media_outbox(account_id,bot_id,start_payload,file_unique_id,file_size,mime_type,
                        chat_id,sender_id,message_id,bot_generation,source_generation)
                    SELECT r.account_id,r.bot_id,r.start_payload,r.file_unique_id,r.file_size,r.mime_type,
                        o.chat_id,o.sender_id,o.message_id,b.health_generation,s.source_generation
                    FROM bot_media_requests r JOIN bot_index_resources x
                      ON x.bot_id=r.bot_id AND x.start_payload=r.start_payload AND x.health<>'dead'
                    JOIN bot_index_bots b ON b.bot_id=r.bot_id AND b.verified AND b.health='live'
                    JOIN bot_index_origins o ON o.bot_id=r.bot_id AND o.start_payload=r.start_payload
                    JOIN bot_index_public_sources s ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id
                    WHERE r.id=$1 ORDER BY o.observed_at DESC LIMIT 1
                    ON CONFLICT(account_id,bot_id,start_payload) DO UPDATE SET file_unique_id=EXCLUDED.file_unique_id,
                      file_size=EXCLUDED.file_size,mime_type=EXCLUDED.mime_type,verified_at=now(),retry_after=NULL,
                      chat_id=EXCLUDED.chat_id,sender_id=EXCLUDED.sender_id,message_id=EXCLUDED.message_id,
                      bot_generation=EXCLUDED.bot_generation,source_generation=EXCLUDED.source_generation''',row['id'])
                await conn.execute('''UPDATE bot_media_requests r SET verified_bot_generation=v.bot_generation,
                    verified_source_generation=v.source_generation,verified_chat_id=v.chat_id,
                    verified_sender_id=v.sender_id,verified_message_id=v.message_id
                    FROM bot_verified_media_outbox v WHERE r.id=$1 AND v.account_id=r.account_id
                      AND v.bot_id=r.bot_id AND v.start_payload=r.start_payload AND v.file_unique_id=r.file_unique_id''',row['id'])
                await conn.execute(f'''UPDATE bot_media_requests r SET verified_bot_generation=b.health_generation
                    FROM bot_index_bots b WHERE r.id=$1 AND b.bot_id=r.bot_id AND
                      ({bot_direct_local.candidate_sql('r',False)} OR {bot_direct_local.mirror_candidate_sql('r')})''',row['id'])
    return True


async def worker(pool,client,limited_call,account,log):
    async with pool.acquire() as conn:
        import bot_probe
        await conn.execute(bot_probe.SCHEMA)
        # Older versions may have queued automatic per-link validations.
        # Preserve those candidates but do not continue consuming bot starts.
        await conn.execute("UPDATE bot_media_requests SET state='skipped',updated_at=now() WHERE account_id=$1 AND auto_index AND state IN ('pending','running')",account)
        await conn.execute("UPDATE bot_media_requests SET state='pending',updated_at=now() WHERE account_id=$1 AND state='running'",account)
    while True:
        try:
            try:                      # paces itself: one bot at most every ten minutes
                import bot_probe
                await bot_probe.probe_once(pool,client,limited_call,account,log)
            except Exception as e:
                log.info('[bot-probe] deferred: %s',type(e).__name__)
            if not await run_once(pool,client,limited_call,account): await asyncio.sleep(2)
        except Exception as e:
            log.info('[bot-media] request deferred: %s',str(e)[:160])
            await asyncio.sleep(30)
