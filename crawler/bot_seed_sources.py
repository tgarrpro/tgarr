"""Validate the documented public source for an already-owned bot locally."""
import asyncio
import time
import bot_fetch
import bot_index
import bot_links
import bot_local_sources
import bot_peers

INTERVAL=24*3600


async def discover_once(pool,client,limited_call,account,fetch=bot_fetch.search_page,resolve=bot_peers.resolve_source):
    async with pool.acquire() as conn:
        row=await conn.fetchrow('''SELECT b.bot_id,b.username FROM bot_index_bots b
            JOIN bot_account_dialogs d ON d.bot_id=b.bot_id AND d.account_id=$1
            JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id AND s.account_id=d.account_id
            JOIN bot_index_bot_aliases a ON a.bot_id=b.bot_id AND a.alias='sotv'
            WHERE b.verified AND b.health='live' LIMIT 1''',account)
        if not row: return 0
        if await conn.fetchval("SELECT 1 FROM bot_index_public_sources WHERE bot_id=$1 AND chat_username='dianying7'",row['bot_id']):
            return 0
    bot=row['bot_id']
    chat=await asyncio.wait_for(limited_call('resolveUsername',lambda:client.get_chat('dianying7'),username='dianying7'),30)
    chat_id=getattr(chat,'id',None)
    if type(chat_id) is not int or chat_id>=0: return 0
    aliases={}
    for alias in ('sotv','cctv365bot'):
        try:
            user=await asyncio.wait_for(limited_call('resolveUsername',lambda:client.get_users(alias),username=alias),30)
            if getattr(user,'id',None)==bot and getattr(user,'is_bot',False): aliases[alias]=bot
        except Exception: continue
    if 'sotv' not in aliases: return 0
    peer,sender=await asyncio.wait_for(resolve(client,limited_call,chat_id,'dianying7',bot,row['username']),60)
    messages,_=await asyncio.wait_for(fetch(client,limited_call,peer,sender,2**31-1,limit=25),90)
    clean=[]; unique=set(); mids=set()
    for msg in messages:
        mid=getattr(msg,'id',None)
        if (type(mid) is not int or getattr(getattr(msg,'chat',None),'id',None)!=chat_id
                or getattr(getattr(msg,'from_user',None),'id',None)!=bot): continue
        entries=bot_links.extract_message(msg,aliases)
        if entries:
            clean.append((msg,entries)); mids.add(mid); unique.update(e['start'] for e in entries)
    if len(mids)<2 or len(unique)<3: return 0
    async with pool.acquire() as conn:
        async with conn.transaction():
            for alias in aliases:
                await conn.execute('''INSERT INTO bot_index_bot_aliases(alias,bot_id) VALUES($1,$2)
                    ON CONFLICT(alias) DO NOTHING''',alias,bot)
            count=0
            for msg,entries in clean:
                hints=[{'alias':next((a for a in aliases if a==e.get('alias')),row['username']),
                        'start':e['start'],'title':e['title']} for e in entries]
                # All aliases were independently resolved to the same numeric bot.
                hints=[{**h,'alias':row['username']} for h in hints]
                count+=await bot_local_sources.observe(conn,account,chat_id,'dianying7',bot,row['username'],
                                                       msg.id,hints,posted_at=getattr(msg,'date',None))
                await bot_index.remember_public_hints(conn,chat_id,'dianying7',bot,row['username'],msg.id,hints,
                                                      posted_at=getattr(msg,'date',None))
    return count


async def worker(pool,client,limited_call,account,log):
    await asyncio.sleep(45)
    while True:
        try:
            async with pool.acquire() as conn:
                raw=await conn.fetchval("SELECT value FROM config WHERE key='bot_seed_sources_after'")
            try: after=int(raw or 0)
            except (TypeError,ValueError): after=0
            if time.time()<after<=time.time()+INTERVAL:
                await asyncio.sleep(after-time.time()); continue
            await discover_once(pool,client,limited_call,account)
        except Exception as e:
            log.info('[bot-seed-source] deferred: %s',str(e)[:160])
        after=int(time.time()+INTERVAL)
        try:
            async with pool.acquire() as conn:
                await conn.execute('''INSERT INTO config(key,value) VALUES('bot_seed_sources_after',$1)
                    ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',str(after))
        except Exception: pass
        await asyncio.sleep(INTERVAL)
