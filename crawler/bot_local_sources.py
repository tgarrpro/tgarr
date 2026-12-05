"""Build account-local bot indexes from messages already read on Telegram."""
import bot_index
import bot_links
import bot_peers
import asyncio
from datetime import datetime,timezone


async def observe(conn,account,chat,chat_name,sender,sender_name,message_id,hints,posted_at=None):
    if (type(account) is not int or not 0<account<2**63 or type(chat) is not int or chat>=0
            or type(sender) is not int or sender<=0 or type(message_id) is not int or not 0<message_id<2**31
            or not isinstance(chat_name,str) or not bot_index._ALIAS.fullmatch(chat_name)
            or not isinstance(sender_name,str) or not bot_index._ALIAS.fullmatch(sender_name)):
        return 0
    clean=[]
    for h in hints[:500]:
        if not isinstance(h,dict): continue
        alias,start,title=h.get('alias'),h.get('start'),h.get('title')
        if (isinstance(alias,str) and bot_index._ALIAS.fullmatch(alias) and isinstance(start,str)
                and bot_index._START.fullmatch(start) and bot_links.safe_title(title)):
            clean.append((alias,start,title.strip()))
    if not clean: return 0
    if not isinstance(posted_at,datetime): posted_at=None
    elif posted_at.tzinfo is None: posted_at=posted_at.replace(tzinfo=timezone.utc)
    rows=await conn.fetch('''SELECT a.alias,a.bot_id,b.verification_scope FROM bot_index_bot_aliases a
        JOIN bot_index_bots b ON b.bot_id=a.bot_id AND b.verified AND b.health='live'
        JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id AND s.account_id=$1
        JOIN bot_account_dialogs d ON d.account_id=s.account_id AND d.bot_id=s.bot_id
        WHERE a.alias=ANY($2::text[])''',account,list({x[0] for x in clean}))
    allowed={r['alias']:r['bot_id'] for r in rows}
    clean=[(allowed[a],start,title) for a,start,title in clean if a in allowed]
    if not clean: return 0
    await bot_index.discover_names(conn,[r['alias'] for r in rows if r['verification_scope']=='local'],include_verified=True)
    async with conn.transaction():
        await conn.executemany('''INSERT INTO bot_index_public_sources(bot_id,chat_id,chat_username,sender_id,sender_username,source_scope)
            VALUES($1,$2,$3,$4,$5,'local') ON CONFLICT(bot_id,chat_id,sender_id) DO NOTHING''',
            [(bot,chat,chat_name,sender,sender_name) for bot in set(x[0] for x in clean)])
        await conn.executemany('''INSERT INTO bot_index_resources(bot_id,start_payload,title)
            VALUES($1,$2,$3) ON CONFLICT(bot_id,start_payload) DO NOTHING''',clean)
        await conn.executemany('''INSERT INTO bot_index_origins(bot_id,start_payload,chat_id,sender_id,message_id,posted_at,observed_title)
            VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT(bot_id,start_payload,chat_id,sender_id,message_id)
            DO UPDATE SET posted_at=COALESCE(bot_index_origins.posted_at,EXCLUDED.posted_at),
              central_reported_at=CASE WHEN bot_index_origins.observed_title IS DISTINCT FROM EXCLUDED.observed_title THEN NULL ELSE bot_index_origins.central_reported_at END,
              central_retry_after=CASE WHEN bot_index_origins.observed_title IS DISTINCT FROM EXCLUDED.observed_title THEN NULL ELSE bot_index_origins.central_retry_after END,
              observed_title=EXCLUDED.observed_title''',
            [(bot,start,chat,sender,message_id,posted_at,title) for bot,start,title in clean])
    return len(clean)


async def promote_known(pool,account):
    async with pool.acquire() as conn:
        hints=await conn.fetch('''SELECT h.* FROM bot_bootstrap_hints h JOIN bot_index_bot_aliases a ON a.alias=h.alias
            JOIN bot_account_dialogs d ON d.account_id=$1 AND d.bot_id=a.bot_id
            JOIN bot_index_bots b ON b.bot_id=a.bot_id AND b.verified AND b.health='live'
            JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id AND s.account_id=d.account_id
            WHERE NOT EXISTS(SELECT 1 FROM bot_index_origins o WHERE o.bot_id=a.bot_id AND o.start_payload=h.start_payload
              AND o.chat_id=h.chat_id AND o.sender_id=h.sender_id AND o.message_id=h.message_id)
            ORDER BY h.observed_at LIMIT 200''',account)
        for h in hints:
            await observe(conn,account,h['chat_id'],h['chat_username'],h['sender_id'],h['sender_username'],h['message_id'],
                          [{'alias':h['alias'],'start':h['start_payload'],'title':h['title']}],posted_at=h['posted_at'])
    return len(hints)


async def resolve_once(pool,client,limited_call,account):
    async with pool.acquire() as conn:
        alias=await conn.fetchval('''SELECT h.alias FROM bot_bootstrap_hints h
            WHERE NOT EXISTS(SELECT 1 FROM bot_index_bot_aliases a WHERE a.alias=h.alias)
              AND NOT EXISTS(SELECT 1 FROM bot_local_alias_checks c WHERE c.account_id=$1 AND c.alias=h.alias AND c.retry_after>now())
            GROUP BY h.alias ORDER BY count(*) DESC,min(h.observed_at) LIMIT 1''',account)
    if not alias: return False
    user=None
    try:
        user=await asyncio.wait_for(limited_call('resolveUsername',lambda:client.get_users(alias),
                                                 username=alias,wait=False,user=False),timeout=15)
    except Exception: pass
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('''INSERT INTO bot_local_alias_checks(account_id,alias,retry_after)
                VALUES($1,$2,now()+interval '1 day') ON CONFLICT(account_id,alias)
                DO UPDATE SET retry_after=EXCLUDED.retry_after''',account,alias)
            if user and getattr(user,'is_bot',False) and type(getattr(user,'id',None)) is int:
                await conn.execute('''INSERT INTO bot_index_bot_aliases(alias,bot_id)
                    SELECT $2,d.bot_id FROM bot_account_dialogs d JOIN bot_index_bots b ON b.bot_id=d.bot_id
                    WHERE d.account_id=$1 AND d.bot_id=$3 AND b.verified AND b.health='live'
                    ON CONFLICT(alias) DO NOTHING''',account,alias,user.id)
    return True


async def backfill_dates(pool,client,limited_call,account,resolve=bot_peers.resolve_source):
    async with pool.acquire() as conn:
        source=await conn.fetchrow('''SELECT o.bot_id,o.chat_id,o.sender_id,s.chat_username,s.sender_username
            FROM bot_index_origins o JOIN bot_index_public_sources s
              ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id
            JOIN bot_index_bots b ON b.bot_id=o.bot_id AND b.verified AND b.health='live'
            JOIN bot_index_subscriptions sub ON sub.bot_id=o.bot_id AND sub.account_id=$1
            WHERE o.posted_at IS NULL AND (o.date_retry_after IS NULL OR o.date_retry_after<=now())
            ORDER BY o.observed_at DESC LIMIT 1''',account)
        if not source: return 0
        args=(source['bot_id'],source['chat_id'],source['sender_id'])
        rows=await conn.fetch('''SELECT message_id FROM bot_index_origins WHERE bot_id=$1 AND chat_id=$2 AND sender_id=$3
            AND posted_at IS NULL AND (date_retry_after IS NULL OR date_retry_after<=now())
            ORDER BY message_id DESC LIMIT 50''',*args)
        ids=list(dict.fromkeys(r['message_id'] for r in rows))
        await conn.execute('''UPDATE bot_index_origins SET date_retry_after=now()+interval '24 hours'
            WHERE bot_id=$1 AND chat_id=$2 AND sender_id=$3 AND message_id=ANY($4::bigint[]) AND posted_at IS NULL''',*args,ids)
    try:
        await asyncio.wait_for(resolve(client,limited_call,source['chat_id'],source['chat_username'],
                                       source['sender_id'],source['sender_username']),60)
        messages=await asyncio.wait_for(limited_call('get_messages',lambda:client.get_messages(source['chat_id'],ids)),60)
    except Exception:
        return 0
    if not isinstance(messages,(tuple,list)): messages=[messages]
    valid=[]
    for message in messages:
        date=getattr(message,'date',None); mid=getattr(message,'id',None)
        if (mid not in ids or not isinstance(date,datetime) or getattr(message,'empty',False) is True
                or getattr(getattr(message,'chat',None),'id',None)!=source['chat_id']
                or getattr(getattr(message,'from_user',None),'id',None)!=source['sender_id']): continue
        valid.append((date if date.tzinfo else date.replace(tzinfo=timezone.utc),mid))
    if valid:
        async with pool.acquire() as conn:
            await conn.executemany('''UPDATE bot_index_origins o SET posted_at=$1,date_retry_after=NULL
                WHERE o.bot_id=$2 AND o.chat_id=$3 AND o.sender_id=$4 AND o.message_id=$5 AND o.posted_at IS NULL
                  AND EXISTS(SELECT 1 FROM bot_index_public_sources s JOIN bot_index_subscriptions sub ON sub.bot_id=s.bot_id
                    WHERE s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id
                      AND s.chat_username=$6 AND s.sender_username=$7 AND sub.account_id=$8)''',
                [(date,*args,mid,source['chat_username'],source['sender_username'],account) for date,mid in valid])
    return len(valid)


async def worker(pool,client,limited_call,account,log):
    await asyncio.sleep(30)
    while True:
        try:
            promoted=await promote_known(pool,account)
            resolved=await resolve_once(pool,client,limited_call,account)
            # Historical dates are optional display metadata. Fetching every
            # old message merely to fill them scales with the entire index
            # and competes with user downloads for Telegram's request budget.
            # Newly scanned messages already carry their dates.
            await asyncio.sleep(30 if promoted or resolved else 300)
        except Exception as e:
            log.info('[bot-local-source] deferred: %s',str(e)[:160])
            await asyncio.sleep(300)
