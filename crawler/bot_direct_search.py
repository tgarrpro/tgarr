"""Authorized, account-local direct search of a supported resource bot.

Candidates and page checkpoints remain local. This worker never contributes
private dialog data and never exposes unverified entries as media.
"""
import asyncio
import time
from datetime import datetime,timezone
import bot_direct_jobs as jobs
import bot_direct_protocol as protocol
import bot_manual_harvest as manual
import bot_media


async def _eligible(conn,account,bot,query):
    return await conn.fetchrow('''SELECT b.username FROM bot_direct_permissions p
        JOIN bot_index_bots b ON b.bot_id=p.bot_id AND b.verified AND b.health='live'
        JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id AND sub.account_id=p.account_id
        WHERE p.account_id=$1 AND p.bot_id=$2 AND p.enabled AND p.adapter='sotv-v1'
          AND length(regexp_replace(lower($3),'[^[:alnum:]]','','g'))>=2
          AND EXISTS(SELECT 1 FROM bot_index_bot_aliases a WHERE a.bot_id=b.bot_id AND a.alias='sotv')
          AND EXISTS(SELECT 1 FROM bot_index_public_sources s WHERE s.bot_id=b.bot_id)
          AND EXISTS(SELECT 1 FROM bot_media_requests r WHERE r.account_id=p.account_id AND r.bot_id=b.bot_id
            AND r.state='ready' AND r.file_unique_id IS NOT NULL AND r.media_verified_at>now()-interval '45 days'
            AND r.verified_bot_generation=b.health_generation
            AND strpos(regexp_replace(lower(coalesce(r.source_title,'') || ' ' || coalesce(r.file_name,'')),
              '[^[:alnum:]]','','g'),regexp_replace(lower($3),'[^[:alnum:]]','','g'))>0)''',account,bot,query)


def _outgoing(message,account):
    return bool(getattr(message,'outgoing',False) or getattr(getattr(message,'from_user',None),'id',None)==account)


def _quiet(messages,account):
    for message in messages:
        if _outgoing(message,account):
            date=getattr(message,'date',None)
            if not isinstance(date,datetime): return False
            if date.tzinfo is None: date=date.replace(tzinfo=timezone.utc)
            return time.time()-date.timestamp()>=bot_media.QUIET_SECONDS
    return True


def _page_candidates(messages,account,bot,query,aliases,request_id):
    if any(type(getattr(m,'id',None)) is int and m.id>request_id and _outgoing(m,account) for m in messages):
        raise ValueError('dialog changed')
    result=[]
    for message in messages:
        if type(getattr(message,'id',None)) is not int or message.id<=request_id: continue
        if not manual.matching_entries(message,bot,query,aliases): continue
        try: page=protocol.page_info(message,bot,aliases)
        except ValueError: continue
        result.append((message,page))
    return result


async def execute(pool,client,limited_call,account,job,history=bot_media._recent_history):
    bot,query,job_id=job['bot_id'],job['query'],job['id']
    async def defer_preflight():
        async with pool.acquire() as conn:
            if job['request_message_id'] is None:
                await jobs.defer_unsent(conn,account,job_id,3600)
            else:
                await jobs.finish(conn,account,job_id,retry_seconds=3600)
    async with bot_media._lock(account,bot):
        async with pool.acquire() as conn:
            approved=await _eligible(conn,account,bot,query)
            blocked=await conn.fetchval('''SELECT 1 FROM bot_media_bot_backoff
                WHERE account_id=$1 AND bot_id=$2 AND retry_after>now()''',account,bot)
            aliases={r['alias']:bot for r in await conn.fetch('SELECT alias FROM bot_index_bot_aliases WHERE bot_id=$1',bot)} if approved and not blocked else {}
        if not approved or blocked or not aliases:
            await defer_preflight()
            return 'deferred'
        try:
            me=await asyncio.wait_for(limited_call('get_me',client.get_me,wait=False,user=True),5)
            user=await asyncio.wait_for(limited_call('resolveUsername',lambda:client.get_users(approved['username']),
                                                       username=approved['username'],wait=False,user=True),5)
            if getattr(me,'id',None)!=account or getattr(user,'id',None)!=bot or getattr(user,'is_bot',None) is not True:
                raise ValueError('identity changed')
            async def get_history():
                async with pool.acquire() as conn:
                    if not await _eligible(conn,account,bot,query): raise PermissionError('authorization changed')
                return await asyncio.wait_for(limited_call('get_chat_history',lambda:history(client,bot),wait=False,user=True),10)
            messages=await get_history()
        except Exception:
            await defer_preflight()
            return 'deferred'

        request_id=job['request_message_id']
        if request_id is None:
            if not _quiet(messages,account):
                async with pool.acquire() as conn: await jobs.defer_unsent(conn,account,job_id,60)
                return 'deferred'
            async with pool.acquire() as conn:
                if not await _eligible(conn,account,bot,query) or not await jobs.begin_send(conn,account,job_id): return 'deferred'
            entered=False
            async def send_once():
                nonlocal entered
                entered=True
                return await client.send_message(bot,query)
            try:
                sent=await asyncio.wait_for(limited_call('bot_search',send_once,wait=False,user=True),15)
                request_id=getattr(sent,'id',None)
                async with pool.acquire() as conn:
                    if not await jobs.sent(conn,account,job_id,request_id): raise ValueError('stale job')
            except Exception:
                async with pool.acquire() as conn:
                    if not entered and await jobs.defer_before_send(conn,account,job_id,300): return 'deferred'
                    await jobs.finish(conn,account,job_id)
                return 'ambiguous'

        async def finish(complete=False,seconds=3600):
            async with pool.acquire() as conn:
                return await jobs.finish(conn,account,job_id,complete=complete,retry_seconds=None if complete else seconds)
        try:
            # A just-sent search may take several seconds; never send it twice.
            pages=[]
            for attempt in range(4):
                messages=await get_history()
                pages=_page_candidates(messages,account,bot,query,aliases,request_id)
                if pages: break
                if attempt<3: await asyncio.sleep(2)
            if not pages:
                await finish(); return 'partial'
            async with pool.acquire() as conn:
                current=await conn.fetchrow('SELECT cursor_message_id,cursor_digest,pages,callback_inflight FROM bot_direct_search_jobs WHERE id=$1 AND account_id=$2',job_id,account)
                seen={r['digest'] for r in await conn.fetch('SELECT digest FROM bot_direct_seen_pages WHERE job_id=$1',job_id)}
            if not current or current['callback_inflight']:
                await finish(); return 'ambiguous'
            prior=current['pages'] or 0; resume_digest=current['cursor_digest']
            if prior:
                first=next((m for m,p in pages if m.id==current['cursor_message_id'] and p['digest']==resume_digest),None)
                if first is None:
                    await finish(); return 'partial'
            else:
                # Fresh sotv searches must start on the first results page.
                first,page=min(pages,key=lambda pair:pair[0].id)
                if page['has_previous'] or (page['page_number'] is not None and page['page_number']!=1):
                    await finish(); return 'partial'
            last={'digest':resume_digest}
            async def save(page):
                async with pool.acquire() as conn:
                    if not await jobs.save_page(conn,account,job_id,page): raise ValueError('stale page')
                last['digest']=page['digest']
                seen.add(page['digest'])
            async def press(mid,data):
                from pyrogram import raw
                latest=await get_history()
                _page_candidates(latest,account,bot,query,aliases,request_id)
                async with pool.acquire() as conn:
                    if not await _eligible(conn,account,bot,query) or not await jobs.before_callback(conn,account,job_id,mid,last['digest']):
                        raise ValueError('search no longer authorized')
                entered=False
                try:
                    peer=await limited_call('get_chat',lambda:client.resolve_peer(bot),wait=False,user=True)
                    async def invoke_once():
                        nonlocal entered
                        entered=True
                        return await client.invoke(raw.functions.messages.GetBotCallbackAnswer(peer=peer,msg_id=mid,data=data),
                                                   retries=1,sleep_threshold=0)
                    await asyncio.wait_for(limited_call('bot_callback',invoke_once,wait=False,user=True),30)
                except Exception:
                    if not entered:
                        async with pool.acquire() as conn:
                            await jobs.cancel_before_callback(conn,account,job_id,mid,last['digest'])
                    raise
            async def read(mid):
                for attempt in range(4):
                    latest=await get_history()
                    found=_page_candidates(latest,account,bot,query,aliases,request_id)
                    changed=[(m,p) for m,p in found if m.id>=mid and p['digest']!=last['digest'] and p['digest'] not in seen]
                    if len(changed)==1: return changed[0][0]
                    if len(changed)>1: raise ValueError('ambiguous page transition')
                    if attempt<3: await asyncio.sleep(2)
                raise TimeoutError('no page transition')
            outcome=await protocol.walk_pages(first,bot,aliases,save,press,read,seen=seen,
                resume_digest=resume_digest if prior else None,resume_message_id=current['cursor_message_id'] if prior else None,
                pages_before=prior,end_detector=protocol.sotv_end_after_first_page)
            return await finish(outcome['status']=='complete',60 if outcome['reason']=='page-cap' else 3600)
        except Exception:
            await finish(); return 'partial'


async def reconcile(pool,client,limited_call,account,job,history=bot_media._recent_history):
    """Inspect a timed-out callback without sending or clicking anything."""
    bot,query,job_id=job['bot_id'],job['query'],job['id']
    async def defer():
        async with pool.acquire() as conn:
            await jobs.finish(conn,account,job_id,retry_seconds=86400)
        return 'ambiguous'
    async with bot_media._lock(account,bot):
        try:
            async with pool.acquire() as conn:
                approved=await _eligible(conn,account,bot,query)
                blocked=await conn.fetchval('''SELECT 1 FROM bot_media_bot_backoff
                    WHERE account_id=$1 AND bot_id=$2 AND retry_after>now()''',account,bot)
                aliases={r['alias']:bot for r in await conn.fetch(
                    'SELECT alias FROM bot_index_bot_aliases WHERE bot_id=$1',bot)} if approved else {}
            if not approved or blocked or not aliases: return await defer()
            me=await asyncio.wait_for(limited_call('get_me',client.get_me,wait=False,user=True),5)
            user=await asyncio.wait_for(limited_call('resolveUsername',lambda:client.get_users(approved['username']),
                                                       username=approved['username'],wait=False,user=True),5)
            if getattr(me,'id',None)!=account or getattr(user,'id',None)!=bot or getattr(user,'is_bot',None) is not True:
                return await defer()
            messages=await asyncio.wait_for(limited_call('get_chat_history',lambda:history(client,bot),wait=False,user=True),10)
            if not _quiet(messages,account): return await defer()
            pages=_page_candidates(messages,account,bot,query,aliases,job['request_message_id'])
            found=[p for m,p in pages if m.id>=job['cursor_message_id']
                and p['page_number']==job['cursor_page']+1 and p['page_total']==job['cursor_page_total']
                and p['digest']!=job['cursor_digest']]
            if len(found)!=1: return await defer()
            async with pool.acquire() as conn:
                saved=bool(await _eligible(conn,account,bot,query)) and await jobs.save_reconciled_page(conn,account,job_id,found[0])
                if saved:
                    # Only an explicit last-page fraction is sufficient here.
                    return await jobs.finish(conn,account,job_id,complete=found[0]['complete'],
                                             retry_seconds=None if found[0]['complete'] else 60)
            return await defer()
        except Exception:
            return await defer()


async def worker(pool,client,limited_call,account,log):
    async with pool.acquire() as conn: await jobs.recover_interrupted(conn,account)
    while True:
        try:
            async with pool.acquire() as conn:
                job=await jobs.claim(conn,account)
                needs_reconcile=False
                if not job:
                    job=await jobs.claim_reconcile(conn,account)
                    needs_reconcile=bool(job)
            if not job:
                await asyncio.sleep(5); continue
            if needs_reconcile: await reconcile(pool,client,limited_call,account,job)
            else: await execute(pool,client,limited_call,account,job)
        except Exception as error:
            log.info('[bot-direct-search] deferred: %s',type(error).__name__)
            await asyncio.sleep(30)
