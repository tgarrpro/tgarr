"""Opt-in, low-frequency background synchronization for subscribed bot mirrors.

This module is not wired into the application yet. It never queries Telegram
and is not used by foreground search. Every network request uses the shared
upload/download budgets in bot_resource_transport.
"""
import asyncio
import random
import time

import bot_resource_mirror as mirror
import bot_resource_transport as transport
import central_download_budget
import upload_budget

INTERVAL=6*3600
CAPABILITY_INTERVAL=24*3600
MAX_REQUESTS_PER_ROUND=16
MAX_STEPS_PER_ROUND=40
_capability_lock=asyncio.Lock()


async def has_work(conn,account):
    return bool(await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM bot_index_subscriptions s
      JOIN bot_account_dialogs d ON d.account_id=s.account_id AND d.bot_id=s.bot_id
      JOIN bot_index_bots b ON b.bot_id=s.bot_id AND b.verified AND b.health='live' WHERE s.account_id=$1)
      OR EXISTS(SELECT 1 FROM bot_mirror_finish_outbox WHERE account_id=$1)
      OR EXISTS(SELECT 1 FROM bot_mirror_snapshot x WHERE x.account_id=$1 AND (
        x.schema_version<>2 OR NOT EXISTS(SELECT 1 FROM bot_index_subscriptions s JOIN bot_account_dialogs d
          ON d.account_id=s.account_id AND d.bot_id=s.bot_id WHERE s.account_id=x.account_id AND s.bot_id=x.bot_id)
        OR EXISTS(SELECT 1 FROM bot_index_bots b WHERE b.bot_id=x.bot_id AND b.verified AND b.health='live')))''',account))


async def _busy(conn):
    busy=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM downloads WHERE status IN ('pending','downloading'))
      OR EXISTS(SELECT 1 FROM bot_media_requests WHERE state='running' OR download_state='downloading')
      OR EXISTS(SELECT 1 FROM bot_direct_search_jobs WHERE state IN ('running','sending'))
      OR EXISTS(SELECT 1 FROM bot_direct_harvest_jobs WHERE state='running')''')
    if not busy and await conn.fetchval("SELECT to_regclass('debrid_jobs') IS NOT NULL"):
        busy=await conn.fetchval("SELECT EXISTS(SELECT 1 FROM debrid_jobs WHERE state='downloading')")
    return bool(busy)


async def capability(pool,network):
    async with _capability_lock:
        return await _capability(pool,network)


async def _capability(pool,network):
    async with pool.acquire() as conn:
        rows=await conn.fetch("SELECT key,value FROM config WHERE key=ANY($1::text[])",
          ['bot_mirror_capability_until','bot_mirror_capability_protocol'])
    values={r['key']:r['value'] for r in rows};now=int(time.time())
    try:until=int(values.get('bot_mirror_capability_until') or 0)
    except (TypeError,ValueError):until=0
    if now<until<=now+CAPABILITY_INTERVAL+7200:
        return values.get('bot_mirror_capability_protocol')=='bot-resource-mirror-v1',False
    protocol=''
    try:
        if await network.capabilities():protocol='bot-resource-mirror-v1'
    except transport.Unsupported:
        pass
    # Temporary network/server failures are retried by the ordinary scheduler;
    # only an explicit unsupported response is cached for a whole day.
    until=now+CAPABILITY_INTERVAL+random.randint(0,3600)
    async with pool.acquire() as conn:
        await conn.executemany('''INSERT INTO config(key,value) VALUES($1,$2)
          ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',
          [('bot_mirror_capability_until',str(until)),('bot_mirror_capability_protocol',protocol)])
    return bool(protocol),True


async def _release_orphan(conn,account):
    async with conn.transaction():
        row=await conn.fetchrow('''SELECT x.token,x.bot_id FROM bot_mirror_snapshot x
          WHERE x.account_id=$1 AND (x.schema_version<>2 OR NOT EXISTS(SELECT 1 FROM bot_index_subscriptions s
            JOIN bot_account_dialogs d ON d.account_id=s.account_id AND d.bot_id=s.bot_id
            WHERE s.account_id=x.account_id AND s.bot_id=x.bot_id))
          ORDER BY x.updated_at LIMIT 1 FOR UPDATE''',account)
        if not row:return False
        await conn.execute('''INSERT INTO bot_mirror_finish_outbox(token,account_id,bot_id) VALUES($1,$2,$3)
          ON CONFLICT DO NOTHING''',row['token'],account,row['bot_id'])
        await conn.execute('DELETE FROM bot_mirror_snapshot WHERE token=$1',row['token'])
        return True


async def _discard_snapshot(conn,account,token):
    await conn.execute('DELETE FROM bot_mirror_snapshot WHERE account_id=$1 AND token=$2',account,token)


async def _snapshot_step(pool,network,account):
    async with pool.acquire() as conn:
        row=await conn.fetchrow('''SELECT x.bot_id,x.token,x.phase,x.next_location,x.replay_cursor
          FROM bot_mirror_snapshot x JOIN bot_index_subscriptions s ON s.account_id=x.account_id AND s.bot_id=x.bot_id
          JOIN bot_account_dialogs d ON d.account_id=s.account_id AND d.bot_id=s.bot_id
          JOIN bot_index_bots b ON b.bot_id=s.bot_id AND b.verified AND b.health='live'
          WHERE x.account_id=$1 ORDER BY x.updated_at LIMIT 1''',account)
        if not row:
            bot=await conn.fetchval('''SELECT c.bot_id FROM bot_mirror_cursor c
              JOIN bot_index_subscriptions s ON s.account_id=c.account_id AND s.bot_id=c.bot_id
              JOIN bot_account_dialogs d ON d.account_id=s.account_id AND d.bot_id=s.bot_id
              JOIN bot_index_bots b ON b.bot_id=s.bot_id AND b.verified AND b.health='live'
              WHERE c.account_id=$1 AND NOT c.valid AND NOT EXISTS(SELECT 1 FROM bot_mirror_snapshot x
                WHERE x.account_id=c.account_id AND x.bot_id=c.bot_id) ORDER BY c.bot_id LIMIT 1''',account)
        else:bot=None
    if not row and not bot:return False
    if not row:
        token,anchor=await network.start_snapshot(bot)
        async with pool.acquire() as conn:
            if not await mirror.begin_snapshot(conn,account,bot,token,anchor):
                await conn.execute('''INSERT INTO bot_mirror_finish_outbox(token,account_id,bot_id)
                  VALUES($1,$2,$3) ON CONFLICT DO NOTHING''',token,account,bot)
        return True
    try:
        if row['phase']=='snapshot':
            page=await network.snapshot_page(row['token'],row['next_location'])
            async with pool.acquire() as conn:
                await mirror.stage_snapshot_page(conn,account,row['bot_id'],row['token'],row['next_location'],page,transport.MAX_ITEMS)
        elif row['phase']=='replay':
            pages,more=await network.delta([(row['bot_id'],row['replay_cursor'])])
            if more or len(pages)!=1:raise ValueError('invalid snapshot replay')
            if pages[0].get('reset'):
                async with pool.acquire() as conn:await _discard_snapshot(conn,account,row['token'])
            else:
                async with pool.acquire() as conn:
                    await mirror.stage_replay_page(conn,account,row['bot_id'],row['token'],row['replay_cursor'],pages[0])
        elif row['phase']=='barrier':
            ready=await network.snapshot_ready(row['token'],row['replay_cursor'])
            async with pool.acquire() as conn:
                if ready:await mirror.activate_snapshot(conn,account,row['bot_id'],row['token'],row['replay_cursor'],True)
                else:await conn.execute("UPDATE bot_mirror_snapshot SET phase='replay',updated_at=now() WHERE account_id=$1 AND token=$2 AND phase='barrier'",account,row['token'])
        else:raise ValueError('invalid snapshot state')
    except transport.FeedError as error:
        if error.status!=410:raise
        async with pool.acquire() as conn:await _discard_snapshot(conn,account,row['token'])
    return True


async def _invalidate(conn,account,bot,version):
    async with conn.transaction():
        subscribed=await conn.fetchval('''SELECT 1 FROM bot_index_subscriptions s JOIN bot_account_dialogs d
          ON d.account_id=s.account_id AND d.bot_id=s.bot_id WHERE s.account_id=$1 AND s.bot_id=$2 FOR SHARE OF s,d''',account,bot)
        if not subscribed:return False
        await conn.execute('INSERT INTO bot_mirror_cursor(account_id,bot_id) VALUES($1,$2) ON CONFLICT DO NOTHING',account,bot)
        return bool(await conn.fetchval('''UPDATE bot_mirror_cursor SET valid=false
          WHERE account_id=$1 AND bot_id=$2 AND version=$3 AND valid RETURNING true''',account,bot,version))


async def _delta_step(pool,network,account):
    key='bot_mirror_round_robin_'+str(account)
    async with pool.acquire() as conn:
        raw=await conn.fetchval('SELECT value FROM config WHERE key=$1',key) or '0'
        try:cursor=int(raw)
        except (ValueError,TypeError):cursor=0
        if not 0<=cursor<2**63:cursor=0
        async def selected(after):
            return await conn.fetch('''SELECT b.bot_id,COALESCE(c.version,0) AS version FROM bot_index_bots b
              JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id AND s.account_id=$1
              JOIN bot_account_dialogs d ON d.account_id=s.account_id AND d.bot_id=s.bot_id
              LEFT JOIN bot_mirror_cursor c ON c.account_id=s.account_id AND c.bot_id=s.bot_id
              WHERE b.verified AND b.health='live' AND COALESCE(c.valid,true) AND b.bot_id>$2 ORDER BY b.bot_id LIMIT $3''',
              account,after,transport.MAX_BOTS)
        rows=await selected(cursor)
        if not rows and cursor:rows=await selected(0)
    if not rows:return False,False
    cursors=[(r['bot_id'],r['version']) for r in rows]
    pages,more=await network.delta(cursors)
    if not pages:raise ValueError('empty delta batch')
    async with pool.acquire() as conn:
        for page in pages:
            bot=page['bot_id'];after=dict(cursors)[bot]
            if page.get('reset'):await _invalidate(conn,account,bot,after)
            else:await mirror.apply_page(conn,account,bot,after,page)
        await conn.execute('''INSERT INTO config(key,value) VALUES($1,$2)
          ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',key,str(pages[-1]['bot_id']))
    hot=more or any(page.get('reset') or len(page.get('items',()))>=transport.MAX_ITEMS for page in pages)
    return True,hot


async def step(pool,network,account,prefer_snapshot):
    async with pool.acquire() as conn:
        pending=await conn.fetchval('''SELECT token FROM bot_mirror_finish_outbox WHERE account_id=$1
          ORDER BY created_at LIMIT 1''',account)
    if pending:
        try:await network.finish_snapshot(pending)
        except transport.FeedError as error:
            if error.status!=410:raise
        async with pool.acquire() as conn:await conn.execute('DELETE FROM bot_mirror_finish_outbox WHERE token=$1 AND account_id=$2',pending,account)
        return True,True
    async with pool.acquire() as conn:
        if await _release_orphan(conn,account):return True,False
    if prefer_snapshot and await _snapshot_step(pool,network,account):return True,True
    used,hot=await _delta_step(pool,network,account)
    if used:
        if not hot and not prefer_snapshot:
            async with pool.acquire() as conn:
                hot=bool(await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM bot_mirror_snapshot x
                    JOIN bot_index_subscriptions s ON s.account_id=x.account_id AND s.bot_id=x.bot_id
                    JOIN bot_account_dialogs d ON d.account_id=s.account_id AND d.bot_id=s.bot_id
                    JOIN bot_index_bots b ON b.bot_id=s.bot_id AND b.verified AND b.health='live' WHERE x.account_id=$1)
                  OR EXISTS(SELECT 1 FROM bot_mirror_cursor c JOIN bot_index_subscriptions s
                    ON s.account_id=c.account_id AND s.bot_id=c.bot_id JOIN bot_account_dialogs d
                    ON d.account_id=s.account_id AND d.bot_id=s.bot_id JOIN bot_index_bots b
                    ON b.bot_id=s.bot_id AND b.verified AND b.health='live' WHERE c.account_id=$1 AND NOT c.valid)''',account))
        return hot,True
    if not prefer_snapshot and await _snapshot_step(pool,network,account):return True,True
    return False,False


async def worker(pool,base_url,user_agent,account,log,download_limit=None,upload_limit=None):
    if type(account) is not int or not 0<account<2**63:return
    await asyncio.sleep(random.uniform(60,180))
    key='bot_mirror_next_at_'+str(account)
    while True:
        delay=INTERVAL
        try:
            async with pool.acquire() as conn:
                await mirror.ensure_schema(conn)
                await central_download_budget.ensure_schema(conn)
                await upload_budget.ensure_schema(conn)
                now=int(time.time())
                raw=await conn.fetchval('SELECT value FROM config WHERE key=$1',key)
                try:due=int(raw or 0)
                except (ValueError,TypeError):due=0
                if not due or due>now+INTERVAL+7200:
                    due=now+int(random.uniform(600,INTERVAL))
                    await conn.execute('''INSERT INTO config(key,value) VALUES($1,$2)
                      ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',key,str(due))
                if due>now:
                    delay=min(due-now,3600)
                else:delay=0
            if delay:
                await asyncio.sleep(delay)
                continue
            async with pool.acquire() as conn:
                uuid=await conn.fetchval("SELECT value FROM config WHERE key='instance_uuid'")
                work=await has_work(conn,account)
                busy=await _busy(conn)
            if uuid and work and not busy:
                network=transport.Transport(pool,base_url,user_agent,uuid,
                  central_download_budget.daily_limit(download_limit),upload_budget.daily_limit(upload_limit))
                available,requested=await capability(pool,network)
                requests=int(requested)
                interrupted=False
                if available:
                    for index in range(MAX_STEPS_PER_ROUND):
                        if requests>=MAX_REQUESTS_PER_ROUND:break
                        async with pool.acquire() as conn:
                            if await _busy(conn):interrupted=True;break
                        progressed,used=await step(pool,network,account,index%2==0)
                        requests+=int(used)
                        if not progressed:break
                        if used:await asyncio.sleep(random.uniform(2,5))
                delay=300 if interrupted else INTERVAL+int(random.uniform(0,3600))
            else:delay=300
        except (transport.DownloadBudgetExhausted,upload_budget.Exhausted):
            delay=INTERVAL
        except transport.Unsupported:
            delay=INTERVAL
            try:
                async with pool.acquire() as conn:
                    await conn.executemany('''INSERT INTO config(key,value) VALUES($1,$2)
                      ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',
                      [('bot_mirror_capability_until',str(int(time.time()+CAPABILITY_INTERVAL))),('bot_mirror_capability_protocol','')])
            except Exception:pass
        except transport.FeedError as error:
            log.info('[bot-mirror] center deferred: HTTP %d',error.status)
            delay=INTERVAL
        except Exception as error:
            log.info('[bot-mirror] deferred: %s',type(error).__name__)
            delay=3600
        try:
            async with pool.acquire() as conn:
                await conn.execute('''INSERT INTO config(key,value) VALUES($1,$2)
                  ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',key,str(int(time.time()+delay)))
        except Exception:pass
        await asyncio.sleep(min(delay,3600))
