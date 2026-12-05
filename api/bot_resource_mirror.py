"""Staged per-account projection of subscribed bots' center change pages.

Direct/private bot replies never enter this table. Opt-in product queries join
current subscription, bot and source state before exposing a mirrored location.
"""
import json
import re
import uuid

import bot_batch_protocol

MAX_PAGE = 100
_NAME = re.compile(r'^[a-z][a-z0-9_]{0,31}$')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS bot_mirror_cursor (
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,version BIGINT NOT NULL DEFAULT 0,
 PRIMARY KEY(account_id,bot_id));
ALTER TABLE bot_mirror_cursor ADD COLUMN IF NOT EXISTS valid BOOLEAN NOT NULL DEFAULT true;
CREATE TABLE IF NOT EXISTS bot_mirror_bot (
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,state TEXT NOT NULL,generation BIGINT,
 PRIMARY KEY(account_id,bot_id));
CREATE TABLE IF NOT EXISTS bot_mirror_source (
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,chat_id BIGINT NOT NULL,sender_id BIGINT NOT NULL,
 state TEXT NOT NULL,generation BIGINT,chat_username TEXT,sender_username TEXT,
 PRIMARY KEY(account_id,bot_id,chat_id,sender_id));
CREATE TABLE IF NOT EXISTS bot_mirror_location (
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,location_id BIGINT NOT NULL,resource_id BIGINT NOT NULL,
 state TEXT NOT NULL,start_payload TEXT,title TEXT,chat_id BIGINT,sender_id BIGINT,message_id BIGINT,
 bot_generation BIGINT,source_generation BIGINT,verification_basis TEXT,
 PRIMARY KEY(account_id,bot_id,location_id));
CREATE INDEX IF NOT EXISTS bot_mirror_location_live_lookup
 ON bot_mirror_location(account_id,bot_id,start_payload) WHERE state='live';
CREATE TABLE IF NOT EXISTS bot_mirror_snapshot (
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,token UUID NOT NULL UNIQUE,anchor BIGINT NOT NULL,
 next_location BIGINT NOT NULL DEFAULT 0,replay_cursor BIGINT NOT NULL,phase TEXT NOT NULL DEFAULT 'snapshot',
 schema_version INTEGER NOT NULL DEFAULT 2,updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(account_id,bot_id));
ALTER TABLE bot_mirror_snapshot ADD COLUMN IF NOT EXISTS schema_version INTEGER NOT NULL DEFAULT 1;
CREATE TABLE IF NOT EXISTS bot_mirror_snapshot_location (
 token UUID NOT NULL REFERENCES bot_mirror_snapshot(token) ON DELETE CASCADE,location_id BIGINT NOT NULL,
 payload JSONB NOT NULL,PRIMARY KEY(token,location_id));
ALTER TABLE bot_mirror_snapshot_location ADD COLUMN IF NOT EXISTS state TEXT NOT NULL DEFAULT 'live';
CREATE TABLE IF NOT EXISTS bot_mirror_snapshot_bot (
 token UUID PRIMARY KEY REFERENCES bot_mirror_snapshot(token) ON DELETE CASCADE,state TEXT NOT NULL,generation BIGINT);
CREATE TABLE IF NOT EXISTS bot_mirror_snapshot_source (
 token UUID NOT NULL REFERENCES bot_mirror_snapshot(token) ON DELETE CASCADE,chat_id BIGINT NOT NULL,sender_id BIGINT NOT NULL,
 state TEXT NOT NULL,generation BIGINT,chat_username TEXT,sender_username TEXT,PRIMARY KEY(token,chat_id,sender_id));
CREATE TABLE IF NOT EXISTS bot_mirror_finish_outbox (
 token UUID PRIMARY KEY,account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT now());
'''


async def ensure_schema(conn):
    await conn.execute(SCHEMA)


def _id(value, negative=False):
    return type(value) is int and (-(2**63) < value < 0 if negative else 0 < value < 2**63)


def _generation(value):
    return type(value) is int and 0 <= value < 2**63


def validate_page(bot_id, after, page):
    if not _id(bot_id) or not _generation(after) or not isinstance(page, dict):
        raise ValueError('invalid mirror page')
    items, cursor = page.get('items'), page.get('next')
    if not isinstance(items,list) or len(items)>MAX_PAGE or not _generation(cursor) or cursor<after:
        raise ValueError('invalid mirror page')
    last=after
    for entry in items:
        if not isinstance(entry,dict) or not _generation(entry.get('version')) or not last<entry['version']<=cursor:
            raise ValueError('invalid mirror sequence')
        last=entry['version']
        kind,state=entry.get('kind'),entry.get('state')
        if kind not in ('bot','source','location') or state not in ('live','unavailable','dead'):
            raise ValueError('invalid mirror state')
        keys={'version','kind','state'}
        if kind=='bot' and state=='live':keys.add('health_generation')
        if kind=='source':
            keys.update(('chat_id','sender_id'))
            if state=='live':keys.update(('generation','chat_username','sender_username'))
        if kind=='location':
            keys.update(('resource_id','location_id'))
            if state=='live':keys.update(('start_payload','title','chat_id','sender_id','message_id',
                'chat_username','sender_username','bot_generation','source_generation','verification_basis'))
        if set(entry)!=keys:raise ValueError('invalid mirror fields')
        if kind in ('bot','source') and state=='dead':
            raise ValueError('invalid scope state')
        if kind=='bot' and state=='live' and not _generation(entry.get('health_generation')):
            raise ValueError('invalid bot generation')
        if kind=='source':
            if not _id(entry.get('chat_id'),True) or not _id(entry.get('sender_id')):
                raise ValueError('invalid source identity')
            if state=='live' and (not _generation(entry.get('generation')) or any(
                not isinstance(entry.get(name),str) or not _NAME.fullmatch(entry[name])
                for name in ('chat_username','sender_username'))):
                raise ValueError('invalid source')
        if kind=='location':
            if not _id(entry.get('location_id')) or not _id(entry.get('resource_id')):
                raise ValueError('invalid location identity')
            if state=='live':
                if (not _generation(entry.get('bot_generation')) or not _generation(entry.get('source_generation')) or
                    entry.get('verification_basis') not in ('individual','public_consensus') or
                    any(not isinstance(entry.get(name),str) or not _NAME.fullmatch(entry[name])
                        for name in ('chat_username','sender_username'))):
                    raise ValueError('invalid live location')
                bot_batch_protocol.canonical([(bot_id,entry.get('start_payload'),entry.get('chat_id'),
                    entry.get('sender_id'),entry.get('message_id'),entry.get('title'))])
    return items,cursor


def candidate_sql(alias='r',verified=False,match_title=True):
    """Eligibility predicate for a product request backed by a mirror row."""
    if alias not in ('r','br','q','old'):raise ValueError('invalid SQL alias')
    title=f' AND l.title={alias}.source_title' if match_title else ''
    generation=f' AND {alias}.verified_bot_generation=mb.generation' if verified else ''
    return f'''({alias}.mirror_origin AND NOT {alias}.direct_origin AND EXISTS (
      SELECT 1 FROM bot_mirror_location l
      JOIN bot_mirror_cursor mc ON mc.account_id=l.account_id AND mc.bot_id=l.bot_id AND mc.valid
      JOIN bot_mirror_bot mb ON mb.account_id=l.account_id AND mb.bot_id=l.bot_id AND mb.state='live'
        AND mb.generation=l.bot_generation{generation}
      JOIN bot_mirror_source ms ON ms.account_id=l.account_id AND ms.bot_id=l.bot_id
        AND ms.chat_id=l.chat_id AND ms.sender_id=l.sender_id AND ms.state='live' AND ms.generation=l.source_generation
      JOIN bot_index_subscriptions sub ON sub.account_id=l.account_id AND sub.bot_id=l.bot_id
      JOIN bot_account_dialogs d ON d.account_id=sub.account_id AND d.bot_id=sub.bot_id
      JOIN bot_index_bots b ON b.bot_id=l.bot_id AND b.verified AND b.health='live' AND b.health_generation=mb.generation
      JOIN bot_index_public_sources ps ON ps.bot_id=l.bot_id AND ps.chat_id=l.chat_id AND ps.sender_id=l.sender_id
        AND ps.source_generation=ms.generation
      WHERE l.account_id={alias}.account_id AND l.bot_id={alias}.bot_id AND l.start_payload={alias}.start_payload
        AND l.state='live'{title} AND NOT EXISTS(SELECT 1 FROM bot_index_resources dead
          WHERE dead.bot_id=l.bot_id AND dead.start_payload=l.start_payload AND dead.health='dead')))'''


async def _apply_items(conn,account,bot_id,items):
    for item in items:
        kind,state=item['kind'],item['state']
        if kind=='bot':
            await conn.execute('''INSERT INTO bot_mirror_bot(account_id,bot_id,state,generation) VALUES($1,$2,$3,$4)
              ON CONFLICT(account_id,bot_id) DO UPDATE SET state=EXCLUDED.state,
                generation=COALESCE(EXCLUDED.generation,bot_mirror_bot.generation)''',
              account,bot_id,state,item.get('health_generation'))
        elif kind=='source':
            await conn.execute('''INSERT INTO bot_mirror_source(account_id,bot_id,chat_id,sender_id,state,generation,chat_username,sender_username)
              VALUES($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT(account_id,bot_id,chat_id,sender_id) DO UPDATE
              SET state=EXCLUDED.state,generation=COALESCE(EXCLUDED.generation,bot_mirror_source.generation),
                chat_username=COALESCE(EXCLUDED.chat_username,bot_mirror_source.chat_username),
                sender_username=COALESCE(EXCLUDED.sender_username,bot_mirror_source.sender_username)''',
              account,bot_id,item['chat_id'],item['sender_id'],state,item.get('generation'),
              item.get('chat_username'),item.get('sender_username'))
        else:
            live=state=='live'
            if live:
                # Initial location seeding can predate scope events. A live
                # center projection proves the scopes for this generation;
                # never overwrite a scope already known to be unavailable.
                await conn.execute('''INSERT INTO bot_mirror_bot(account_id,bot_id,state,generation)
                  VALUES($1,$2,'live',$3) ON CONFLICT(account_id,bot_id) DO NOTHING''',account,bot_id,item['bot_generation'])
                await conn.execute('''INSERT INTO bot_mirror_source(account_id,bot_id,chat_id,sender_id,state,generation,chat_username,sender_username)
                  VALUES($1,$2,$3,$4,'live',$5,$6,$7) ON CONFLICT(account_id,bot_id,chat_id,sender_id) DO NOTHING''',
                  account,bot_id,item['chat_id'],item['sender_id'],item['source_generation'],item['chat_username'],item['sender_username'])
            changed=await conn.fetchval('''INSERT INTO bot_mirror_location(account_id,bot_id,location_id,resource_id,state,start_payload,title,
                chat_id,sender_id,message_id,bot_generation,source_generation,verification_basis)
              VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)
              ON CONFLICT(account_id,bot_id,location_id) DO UPDATE SET resource_id=EXCLUDED.resource_id,state=EXCLUDED.state,
                start_payload=COALESCE(EXCLUDED.start_payload,bot_mirror_location.start_payload),
                title=COALESCE(EXCLUDED.title,bot_mirror_location.title),chat_id=COALESCE(EXCLUDED.chat_id,bot_mirror_location.chat_id),
                sender_id=COALESCE(EXCLUDED.sender_id,bot_mirror_location.sender_id),message_id=COALESCE(EXCLUDED.message_id,bot_mirror_location.message_id),
                bot_generation=COALESCE(EXCLUDED.bot_generation,bot_mirror_location.bot_generation),
                source_generation=COALESCE(EXCLUDED.source_generation,bot_mirror_location.source_generation),
                verification_basis=COALESCE(EXCLUDED.verification_basis,bot_mirror_location.verification_basis)
              WHERE bot_mirror_location.resource_id=EXCLUDED.resource_id RETURNING location_id''',
              account,bot_id,item['location_id'],item['resource_id'],state,
              *([item[k] for k in ('start_payload','title','chat_id','sender_id','message_id',
                'bot_generation','source_generation','verification_basis')] if live else [None]*8))
            if changed is None:
                raise ValueError('location identity changed')


async def apply_page(conn, account, bot_id, after, page):
    if not _id(account):
        raise ValueError('invalid account')
    items,cursor=validate_page(bot_id,after,page)
    async with conn.transaction():
        # Lock membership until commit; product visibility must still check it
        # on every read so a later unsubscribe takes effect immediately.
        subscribed=await conn.fetchval('''SELECT 1 FROM bot_index_subscriptions s
          JOIN bot_account_dialogs d ON d.account_id=s.account_id AND d.bot_id=s.bot_id
          WHERE s.account_id=$1 AND s.bot_id=$2 FOR SHARE OF s,d''',account,bot_id)
        if not subscribed:
            return False
        await conn.execute('''INSERT INTO bot_mirror_cursor(account_id,bot_id) VALUES($1,$2) ON CONFLICT DO NOTHING''',account,bot_id)
        current=await conn.fetchrow('''SELECT version,valid FROM bot_mirror_cursor WHERE account_id=$1 AND bot_id=$2 FOR UPDATE''',account,bot_id)
        if current['version']!=after or not current['valid']:
            raise ValueError('stale mirror cursor')
        await _apply_items(conn,account,bot_id,items)
        await conn.execute('''UPDATE bot_mirror_cursor SET version=$3 WHERE account_id=$1 AND bot_id=$2''',account,bot_id,cursor)
    return True


async def eligible_locations(conn, account, bot_id, limit=100):
    """Return bounded mirror entries currently usable by this account.

    This is a staging primitive, not a product search endpoint.
    """
    if not _id(account) or not _id(bot_id) or type(limit) is not int or not 1<=limit<=100:
        raise ValueError('invalid mirror request')
    return await conn.fetch('''SELECT l.* FROM bot_mirror_location l
      JOIN bot_mirror_cursor mc ON mc.account_id=l.account_id AND mc.bot_id=l.bot_id AND mc.valid
      JOIN bot_mirror_bot mb ON mb.account_id=l.account_id AND mb.bot_id=l.bot_id AND mb.state='live'
        AND mb.generation=l.bot_generation
      JOIN bot_mirror_source ms ON ms.account_id=l.account_id AND ms.bot_id=l.bot_id
        AND ms.chat_id=l.chat_id AND ms.sender_id=l.sender_id AND ms.state='live'
        AND ms.generation=l.source_generation
      JOIN bot_index_subscriptions sub ON sub.account_id=l.account_id AND sub.bot_id=l.bot_id
      JOIN bot_account_dialogs d ON d.account_id=sub.account_id AND d.bot_id=sub.bot_id
      JOIN bot_index_bots b ON b.bot_id=l.bot_id AND b.verified AND b.health='live'
        AND b.health_generation=mb.generation
      JOIN bot_index_public_sources ps ON ps.bot_id=l.bot_id AND ps.chat_id=l.chat_id AND ps.sender_id=l.sender_id
        AND ps.source_generation=ms.generation
      WHERE l.account_id=$1 AND l.bot_id=$2 AND l.state='live'
        AND NOT EXISTS(SELECT 1 FROM bot_index_resources dead WHERE dead.bot_id=l.bot_id
          AND dead.start_payload=l.start_payload AND dead.health='dead')
      ORDER BY l.location_id LIMIT $3''',account,bot_id,limit)


async def begin_snapshot(conn,account,bot_id,token,anchor):
    """Hide an expired mirror while a fresh snapshot is staged privately."""
    if not _id(account) or not _id(bot_id) or not isinstance(token,uuid.UUID) or not _generation(anchor):
        raise ValueError('invalid snapshot identity')
    async with conn.transaction():
        subscribed=await conn.fetchval('''SELECT 1 FROM bot_index_subscriptions s
          JOIN bot_account_dialogs d ON d.account_id=s.account_id AND d.bot_id=s.bot_id
          WHERE s.account_id=$1 AND s.bot_id=$2 FOR SHARE OF s,d''',account,bot_id)
        if not subscribed:return False
        await conn.execute('INSERT INTO bot_mirror_cursor(account_id,bot_id) VALUES($1,$2) ON CONFLICT DO NOTHING',account,bot_id)
        current=await conn.fetchval('SELECT version FROM bot_mirror_cursor WHERE account_id=$1 AND bot_id=$2 FOR UPDATE',account,bot_id)
        if anchor<current:raise ValueError('snapshot anchor regressed')
        await conn.execute('DELETE FROM bot_mirror_snapshot WHERE account_id=$1 AND bot_id=$2',account,bot_id)
        await conn.execute('''INSERT INTO bot_mirror_snapshot(account_id,bot_id,token,anchor,replay_cursor,schema_version)
          VALUES($1,$2,$3,$4,$4,2)''',account,bot_id,token,anchor)
        await conn.execute('UPDATE bot_mirror_cursor SET valid=false WHERE account_id=$1 AND bot_id=$2',account,bot_id)
    return True


async def stage_snapshot_page(conn,account,bot_id,token,after,page,limit=MAX_PAGE):
    if (not _id(account) or not _id(bot_id) or not isinstance(token,uuid.UUID) or not _generation(after)
        or type(limit) is not int or not 1<=limit<=MAX_PAGE or not isinstance(page,dict)):
        raise ValueError('invalid snapshot page')
    entries=page.get('items');next_id=page.get('next');anchor=page.get('anchor');done=page.get('done')
    if (not isinstance(entries,list) or len(entries)>limit or not _generation(next_id) or not _generation(anchor)
        or type(done) is not bool or done!=(len(entries)<limit)):
        raise ValueError('invalid snapshot page')
    last=after;events=[]
    for index,item in enumerate(entries):
        if not isinstance(item,dict) or not _id(item.get('location_id')) or item['location_id']<=last:
            raise ValueError('invalid snapshot sequence')
        last=item['location_id']
        events.append({**item,'version':index+1,'kind':'location','state':'live'})
    if next_id!=last:raise ValueError('invalid snapshot cursor')
    validate_page(bot_id,0,{'items':events,'next':len(events)})
    async with conn.transaction():
        subscribed=await conn.fetchval('''SELECT 1 FROM bot_index_subscriptions s JOIN bot_account_dialogs d
          ON d.account_id=s.account_id AND d.bot_id=s.bot_id WHERE s.account_id=$1 AND s.bot_id=$2 FOR SHARE OF s,d''',account,bot_id)
        if not subscribed:return False
        row=await conn.fetchrow('''SELECT anchor,next_location,phase,schema_version FROM bot_mirror_snapshot
          WHERE account_id=$1 AND bot_id=$2 AND token=$3 FOR UPDATE''',account,bot_id,token)
        if not row or row['schema_version']!=2 or row['phase']!='snapshot' or row['anchor']!=anchor or row['next_location']!=after:
            raise ValueError('stale snapshot page')
        if entries:
            await conn.executemany('INSERT INTO bot_mirror_snapshot_location(token,location_id,payload) VALUES($1,$2,$3::jsonb)',
              [(token,item['location_id'],json.dumps(item,ensure_ascii=True,separators=(',',':'))) for item in entries])
            await conn.executemany('''INSERT INTO bot_mirror_snapshot_bot(token,state,generation) VALUES($1,'live',$2)
              ON CONFLICT(token) DO NOTHING''',[(token,item['bot_generation']) for item in entries])
            await conn.executemany('''INSERT INTO bot_mirror_snapshot_source(token,chat_id,sender_id,state,generation,chat_username,sender_username)
              VALUES($1,$2,$3,'live',$4,$5,$6) ON CONFLICT(token,chat_id,sender_id) DO NOTHING''',
              [(token,item['chat_id'],item['sender_id'],item['source_generation'],item['chat_username'],item['sender_username']) for item in entries])
        await conn.execute('''UPDATE bot_mirror_snapshot SET next_location=$2,phase=$3,updated_at=now() WHERE token=$1''',
          token,next_id,'replay' if done else 'snapshot')
    return True


async def stage_replay_page(conn,account,bot_id,token,after,page):
    if not _id(account) or not isinstance(token,uuid.UUID):raise ValueError('invalid snapshot identity')
    entries,cursor=validate_page(bot_id,after,page)
    async with conn.transaction():
        subscribed=await conn.fetchval('''SELECT 1 FROM bot_index_subscriptions s JOIN bot_account_dialogs d
          ON d.account_id=s.account_id AND d.bot_id=s.bot_id WHERE s.account_id=$1 AND s.bot_id=$2 FOR SHARE OF s,d''',account,bot_id)
        if not subscribed:return False
        row=await conn.fetchrow('''SELECT replay_cursor,phase,schema_version FROM bot_mirror_snapshot
          WHERE account_id=$1 AND bot_id=$2 AND token=$3 FOR UPDATE''',account,bot_id,token)
        if not row or row['schema_version']!=2 or row['phase']!='replay' or row['replay_cursor']!=after:
            raise ValueError('stale replay page')
        for item in entries:
            kind,state=item['kind'],item['state']
            if kind=='bot':
                await conn.execute('''INSERT INTO bot_mirror_snapshot_bot(token,state,generation) VALUES($1,$2,$3)
                  ON CONFLICT(token) DO UPDATE SET state=EXCLUDED.state,
                    generation=COALESCE(EXCLUDED.generation,bot_mirror_snapshot_bot.generation)''',token,state,item.get('health_generation'))
            elif kind=='source':
                await conn.execute('''INSERT INTO bot_mirror_snapshot_source(token,chat_id,sender_id,state,generation,chat_username,sender_username)
                  VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT(token,chat_id,sender_id) DO UPDATE SET state=EXCLUDED.state,
                    generation=COALESCE(EXCLUDED.generation,bot_mirror_snapshot_source.generation),
                    chat_username=COALESCE(EXCLUDED.chat_username,bot_mirror_snapshot_source.chat_username),
                    sender_username=COALESCE(EXCLUDED.sender_username,bot_mirror_snapshot_source.sender_username)''',
                  token,item['chat_id'],item['sender_id'],state,item.get('generation'),item.get('chat_username'),item.get('sender_username'))
            else:
                if state=='live':
                    await conn.execute('''INSERT INTO bot_mirror_snapshot_bot(token,state,generation) VALUES($1,'live',$2)
                      ON CONFLICT(token) DO NOTHING''',token,item['bot_generation'])
                    await conn.execute('''INSERT INTO bot_mirror_snapshot_source(token,chat_id,sender_id,state,generation,chat_username,sender_username)
                      VALUES($1,$2,$3,'live',$4,$5,$6) ON CONFLICT(token,chat_id,sender_id) DO NOTHING''',
                      token,item['chat_id'],item['sender_id'],item['source_generation'],item['chat_username'],item['sender_username'])
                changed=await conn.fetchval('''INSERT INTO bot_mirror_snapshot_location(token,location_id,payload,state)
                  VALUES($1,$2,$3::jsonb,$4) ON CONFLICT(token,location_id) DO UPDATE SET state=EXCLUDED.state,
                    payload=CASE WHEN EXCLUDED.state='live' THEN EXCLUDED.payload ELSE bot_mirror_snapshot_location.payload END
                  WHERE (bot_mirror_snapshot_location.payload->>'resource_id')::bigint=(EXCLUDED.payload->>'resource_id')::bigint
                  RETURNING location_id''',token,item['location_id'],json.dumps(item,ensure_ascii=True,separators=(',',':')),state)
                if changed is None:raise ValueError('snapshot location identity changed')
        await conn.execute('''UPDATE bot_mirror_snapshot SET replay_cursor=$2,phase=$3,updated_at=now() WHERE token=$1''',
          token,cursor,'barrier' if len(entries)<20 else 'replay')
    return True


async def activate_snapshot(conn,account,bot_id,token,after,barrier_ready):
    """Atomically expose staged data after a verified center catch-up barrier.

    Only the future transport may pass True after a fresh authenticated response
    from the center's per-bot barrier for this token and exact replay cursor.
    """
    if not _id(account) or not _id(bot_id) or not isinstance(token,uuid.UUID) or not _generation(after) or barrier_ready is not True:
        raise ValueError('snapshot catch-up is not confirmed')
    async with conn.transaction():
        # A snapshot swap can copy many rows. Every product read checks current
        # membership, so do not block an unsubscribe for the whole swap.
        subscribed=await conn.fetchval('''SELECT 1 FROM bot_index_subscriptions s JOIN bot_account_dialogs d
          ON d.account_id=s.account_id AND d.bot_id=s.bot_id WHERE s.account_id=$1 AND s.bot_id=$2''',account,bot_id)
        if not subscribed:return False
        session=await conn.fetchrow('''SELECT phase,replay_cursor,anchor,schema_version FROM bot_mirror_snapshot
          WHERE account_id=$1 AND bot_id=$2 AND token=$3 FOR UPDATE''',account,bot_id,token)
        if not session or session['schema_version']!=2 or session['phase']!='barrier' or session['replay_cursor']!=after:
            raise ValueError('stale snapshot catch-up')
        current=await conn.fetchrow('SELECT version,valid FROM bot_mirror_cursor WHERE account_id=$1 AND bot_id=$2 FOR UPDATE',account,bot_id)
        if not current or current['valid'] or current['version']>session['anchor']:
            raise ValueError('snapshot no longer owns the mirror')
        await conn.execute('DELETE FROM bot_mirror_location WHERE account_id=$1 AND bot_id=$2',account,bot_id)
        await conn.execute('DELETE FROM bot_mirror_source WHERE account_id=$1 AND bot_id=$2',account,bot_id)
        await conn.execute('DELETE FROM bot_mirror_bot WHERE account_id=$1 AND bot_id=$2',account,bot_id)
        await conn.execute('''INSERT INTO bot_mirror_bot(account_id,bot_id,state,generation)
          SELECT $1,$2,state,generation FROM bot_mirror_snapshot_bot WHERE token=$3''',account,bot_id,token)
        await conn.execute('''INSERT INTO bot_mirror_source(account_id,bot_id,chat_id,sender_id,state,generation,chat_username,sender_username)
          SELECT $1,$2,chat_id,sender_id,state,generation,chat_username,sender_username
          FROM bot_mirror_snapshot_source WHERE token=$3''',account,bot_id,token)
        await conn.execute('''INSERT INTO bot_mirror_location(account_id,bot_id,location_id,resource_id,state,start_payload,title,
            chat_id,sender_id,message_id,bot_generation,source_generation,verification_basis)
          SELECT $1,$2,location_id,(payload->>'resource_id')::bigint,state,payload->>'start_payload',payload->>'title',
            (payload->>'chat_id')::bigint,(payload->>'sender_id')::bigint,(payload->>'message_id')::bigint,
            (payload->>'bot_generation')::bigint,(payload->>'source_generation')::bigint,payload->>'verification_basis'
          FROM bot_mirror_snapshot_location WHERE token=$3''',account,bot_id,token)
        await conn.execute('UPDATE bot_mirror_cursor SET version=$3,valid=true WHERE account_id=$1 AND bot_id=$2',account,bot_id,after)
        await conn.execute('''INSERT INTO bot_mirror_finish_outbox(token,account_id,bot_id) VALUES($1,$2,$3)
          ON CONFLICT(token) DO NOTHING''',token,account,bot_id)
        await conn.execute('DELETE FROM bot_mirror_snapshot WHERE token=$1',token)
    return True
