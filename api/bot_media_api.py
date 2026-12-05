"""Account-gated local bot search and private-media operations."""
import os
import re
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse, Response, HTMLResponse
import bot_arr
import bot_direct_local
import bot_resource_mirror

_START=re.compile(r'^[A-Za-z0-9_-]{1,64}$')
SCHEMA='''
CREATE TABLE IF NOT EXISTS bot_media_requests (
 id BIGSERIAL PRIMARY KEY,account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,start_payload TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','running','ready','skipped')),
 reply_message_id BIGINT,file_name TEXT,file_size BIGINT,mime_type TEXT,file_unique_id TEXT,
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
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS release_guid TEXT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS release_category TEXT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS release_season INTEGER;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS release_episode INTEGER;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS release_year INTEGER;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS release_quality TEXT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS media_verified_at TIMESTAMPTZ;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS auto_index BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verified_bot_generation BIGINT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verified_source_generation BIGINT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verified_chat_id BIGINT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verified_sender_id BIGINT;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verified_message_id BIGINT;
CREATE UNIQUE INDEX IF NOT EXISTS bot_media_requests_release_guid ON bot_media_requests(release_guid) WHERE release_guid IS NOT NULL;
'''


async def ensure_schema(conn):
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',825013746631)
        await conn.execute(SCHEMA)
        await bot_direct_local.ensure_schema(conn)
        await bot_arr.ensure_schema(conn)
        if _mirror_enabled():await bot_resource_mirror.ensure_schema(conn)


def _mirror_enabled():
    return os.environ.get('TGARR_BOT_RESOURCE_MIRROR_ENABLED','').lower() in ('1','true','yes')


def _managed_file(root,relative):
    if not isinstance(relative,str): return None
    base=os.path.realpath(root); path=os.path.realpath(os.path.join(base,relative)); parent=os.path.dirname(path)
    if (os.path.dirname(parent)!=base or not os.path.basename(parent).startswith('.tgarr-bot-')
            or os.path.basename(path)!='media' or not os.path.isfile(path)): return None
    return path


async def _search_local(pool,account,query,after,audience,adult_rx,blocked_rx,include_mirror=False):
    offset=after
    if offset>1_000_000: return [],after,False
    words=query.strip().lower().split()[:10]
    mirrored='''UNION ALL SELECT l.bot_id,l.start_payload,l.title,b.username,b.title AS bot_title,b.audience,
            false AS direct_origin,true AS mirror_origin
          FROM bot_mirror_location l JOIN bot_mirror_cursor mc ON mc.account_id=l.account_id AND mc.bot_id=l.bot_id AND mc.valid
          JOIN bot_mirror_bot mb ON mb.account_id=l.account_id AND mb.bot_id=l.bot_id AND mb.state='live' AND mb.generation=l.bot_generation
          JOIN bot_mirror_source ms ON ms.account_id=l.account_id AND ms.bot_id=l.bot_id AND ms.chat_id=l.chat_id
            AND ms.sender_id=l.sender_id AND ms.state='live' AND ms.generation=l.source_generation
          JOIN bot_index_subscriptions sub ON sub.account_id=l.account_id AND sub.bot_id=l.bot_id
          JOIN bot_account_dialogs d ON d.account_id=sub.account_id AND d.bot_id=sub.bot_id
          JOIN bot_index_bots b ON b.bot_id=l.bot_id AND b.verified AND b.health='live' AND b.health_generation=mb.generation
          JOIN bot_index_public_sources ps ON ps.bot_id=l.bot_id AND ps.chat_id=l.chat_id AND ps.sender_id=l.sender_id
            AND ps.source_generation=ms.generation
          WHERE l.account_id=$1 AND l.state='live' AND NOT EXISTS(SELECT 1 FROM unnest($2::text[]) word
              WHERE position(word IN lower(l.title))=0)
            AND NOT EXISTS(SELECT 1 FROM bot_index_resources dead WHERE dead.bot_id=l.bot_id
              AND dead.start_payload=l.start_payload AND dead.health='dead')''' if include_mirror else ''
    head='SELECT * FROM (SELECT DISTINCT ON (bot_id,start_payload) * FROM (' if include_mirror else 'SELECT * FROM ('
    tail=') candidates ORDER BY bot_id,start_payload,direct_origin,mirror_origin) hits' if include_mirror else ') hits'
    async with pool.acquire() as conn:
        rows=await conn.fetch(f'''{head} SELECT x.bot_id,x.start_payload,x.title,b.username,b.title AS bot_title,b.audience,false AS direct_origin,false AS mirror_origin
            FROM bot_index_resources x JOIN bot_index_bots b ON b.bot_id=x.bot_id AND b.verified AND b.health='live'
            JOIN bot_index_subscriptions sub ON sub.bot_id=x.bot_id AND sub.account_id=$1
            WHERE x.health<>'dead' AND NOT EXISTS(SELECT 1 FROM unnest($2::text[]) word
                WHERE position(word IN lower(x.title))=0)
              AND EXISTS(SELECT 1 FROM bot_index_origins o JOIN bot_index_public_sources s
                ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id
                WHERE o.bot_id=x.bot_id AND o.start_payload=x.start_payload)
            UNION ALL SELECT d.bot_id,d.start_payload,d.title,b.username,b.title AS bot_title,b.audience,true AS direct_origin,false AS mirror_origin
            FROM bot_direct_candidates d JOIN bot_index_bots b ON b.bot_id=d.bot_id AND b.verified AND b.health='live'
            JOIN bot_index_subscriptions ds ON ds.account_id=d.account_id AND ds.bot_id=d.bot_id
            JOIN bot_direct_permissions dp ON dp.account_id=d.account_id AND dp.bot_id=d.bot_id
              AND dp.enabled AND dp.adapter='sotv-v1'
            WHERE d.account_id=$1
              AND NOT EXISTS(SELECT 1 FROM bot_index_resources dead
                WHERE dead.bot_id=d.bot_id AND dead.start_payload=d.start_payload AND dead.health='dead')
              AND EXISTS(SELECT 1 FROM bot_index_bot_aliases da WHERE da.bot_id=d.bot_id AND da.alias='sotv')
              AND EXISTS(SELECT 1 FROM bot_index_public_sources ps WHERE ps.bot_id=d.bot_id)
              AND EXISTS(SELECT 1 FROM bot_media_requests prior WHERE prior.account_id=d.account_id AND prior.bot_id=d.bot_id
                AND prior.state='ready' AND prior.file_unique_id IS NOT NULL AND prior.media_verified_at>now()-interval '45 days'
                AND prior.verified_bot_generation=b.health_generation)
              AND NOT EXISTS(SELECT 1 FROM unnest($2::text[]) word WHERE position(word IN lower(d.title))=0)
              AND NOT EXISTS(SELECT 1 FROM bot_index_resources x JOIN bot_index_origins o
                ON o.bot_id=x.bot_id AND o.start_payload=x.start_payload JOIN bot_index_public_sources ps
                ON ps.bot_id=o.bot_id AND ps.chat_id=o.chat_id AND ps.sender_id=o.sender_id
                WHERE x.bot_id=d.bot_id AND x.start_payload=d.start_payload AND x.health<>'dead')
            {mirrored}{tail}
            ORDER BY bot_id,start_payload LIMIT 151 OFFSET $3''',account,words,offset)
    items=[]; scanned=0
    for row in rows[:150]:
        scanned+=1
        title=row['title']; username=row['username'] or ''; bot_title=row['bot_title'] or ''
        if not isinstance(title,str) or not title.strip() or not _START.fullmatch(row['start_payload']): continue
        text=' '.join((title,username,bot_title))
        if blocked_rx.search(text): continue
        is_adult=row['audience']=='nsfw' or bool(adult_rx.search(text))
        if (audience=='sfw' and is_adult) or (audience=='nsfw' and not is_adult): continue
        items.append({'bot_id':row['bot_id'],'start':row['start_payload'],'title':title,'username':username,
                      'direct_origin':bool(row.get('direct_origin',False)),
                      'mirror_origin':bool(row.get('mirror_origin',False)),
                      'audience':'nsfw' if is_adult else 'sfw'})
        if len(items)>=50: break
    more=len(rows)>scanned
    cursor=offset+scanned if more else after
    return items,cursor,bool(rows)


async def search(pool,base,account,query,after,audience,adult_rx,blocked_rx):
    if (type(account) is not int or not 0<account<2**63 or not isinstance(query,str)
            or not 2<=len(query.strip())<=100 or type(after) is not int or not 0<=after<2**63):
        raise ValueError('invalid search')
    if type(audience) is bool: audience='any' if audience else 'sfw'
    if audience not in ('sfw','nsfw','any'): audience='sfw'
    items,cursor,_=await _search_local(pool,account,query,after,audience,adult_rx,blocked_rx,_mirror_enabled())
    return items,cursor


async def enqueue_search_hit(conn,account,item):
    """Recheck local eligibility before creating an on-demand bot request."""
    return await conn.fetchval(f'''INSERT INTO bot_media_requests(account_id,bot_id,start_payload,source_title,source_audience,direct_origin,mirror_origin)
      SELECT $1,$2,$3,$4,$5,$6,$7 FROM bot_index_bots b JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id
      WHERE b.bot_id=$2 AND s.account_id=$1 AND b.verified AND b.health='live'
        AND (NOT $6::boolean OR EXISTS(SELECT 1 FROM bot_direct_candidates d JOIN bot_direct_permissions p
          ON p.account_id=d.account_id AND p.bot_id=d.bot_id AND p.enabled AND p.adapter='sotv-v1'
          WHERE d.account_id=$1 AND d.bot_id=$2 AND d.start_payload=$3 AND d.title=$4))
        AND (NOT $7::boolean OR EXISTS(SELECT 1 FROM (SELECT $1::bigint AS account_id,$2::bigint AS bot_id,
          $3::text AS start_payload,$4::text AS source_title,true AS mirror_origin,false AS direct_origin) r
          WHERE {bot_direct_local.mirror_candidate_sql('r')}))
        AND NOT EXISTS(SELECT 1 FROM bot_index_resources dead WHERE dead.bot_id=$2 AND dead.start_payload=$3 AND dead.health='dead')
      ON CONFLICT(account_id,bot_id,start_payload) DO UPDATE SET
        state=CASE WHEN bot_media_requests.state='skipped' THEN 'pending' ELSE bot_media_requests.state END,
        auto_index=false,source_title=EXCLUDED.source_title,source_audience=EXCLUDED.source_audience,
        direct_origin=EXCLUDED.direct_origin,mirror_origin=EXCLUDED.mirror_origin,updated_at=now() RETURNING id''',
      account,item['bot_id'],item['start'],item['title'],item['audience'],item['direct_origin'],item.get('mirror_origin',False))


def mount(app,get_pool,get_account,get_base,get_adult,adult_regex,blocked_regex,root='/downloads',get_audience=None):
    adult_rx=re.compile(adult_regex,re.I)

    async def account():
        value=get_account()
        if type(value) is not int or not 0<value<2**63: raise HTTPException(404,'not found')
        return value

    async def find(query,after,who):
        adult=await get_adult()
        audience=(await get_audience()) if adult and get_audience else ('any' if adult else 'sfw')
        try: return await search(get_pool(),get_base(),who,query,after,audience,adult_rx,blocked_regex())
        except (ValueError,TypeError): raise HTTPException(400,'invalid search') from None
        except Exception: return [],after

    @app.get('/api/bot-media/search')
    async def search_route(q: str,after: int=0):
        who=await account(); items,next_after=await find(q,after,who)
        return {'items':items,'next':next_after}

    @app.post('/api/bot-media/resolve')
    async def resolve_route(request: Request):
        who=await account()
        try: body=await request.json()
        except Exception: raise HTTPException(400,'invalid request') from None
        if not isinstance(body,dict): raise HTTPException(400,'invalid request')
        bot,start,query,after=(body.get(k) for k in ('bot_id','start','query','after'))
        if type(bot) is not int or not 0<bot<2**63 or not isinstance(start,str) or not _START.fullmatch(start):
            raise HTTPException(404,'not found')
        items,_=await find(query,after,who)
        item=next((i for i in items if i['bot_id']==bot and i['start']==start),None)
        if not item: raise HTTPException(404,'not found')
        async with get_pool().acquire() as conn:
            value=await enqueue_search_hit(conn,who,item)
        if not value: raise HTTPException(404,'not found')
        return {'id':value}

    async def allowed_row(who,ident):
        adult=await get_adult()
        async with get_pool().acquire() as conn:
            row=await conn.fetchrow(f'''SELECT r.*,b.username,b.title,b.audience FROM bot_media_requests r
                JOIN bot_index_bots b ON b.bot_id=r.bot_id AND b.verified AND b.health='live'
                JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id AND s.account_id=r.account_id
                WHERE r.id=$1 AND r.account_id=$2 AND ((NOT r.direct_origin AND NOT r.mirror_origin)
                  OR {bot_direct_local.eligible_sql('r')})''',ident,who)
        if not row: raise HTTPException(404,'not found')
        text=' '.join(x or '' for x in (row['username'],row['title'],row['file_name'],row['source_title']))
        if blocked_regex().search(text) or (not adult and (row['audience']=='nsfw' or row['source_audience']=='nsfw' or adult_rx.search(text))):
            raise HTTPException(404,'not found')
        return row

    @app.get('/api/bot-media/{ident}')
    async def status_route(ident: int):
        who=await account(); row=await allowed_row(who,ident)
        if row['state']=='skipped': return {'state':'skipped'}
        if row['state']!='ready': return {'state':'pending'}
        if row['file_unique_id'] is None or row['download_state']=='skipped': return {'state':'skipped'}
        if row['download_state']=='ready' and _managed_file(root,row['local_path']): return {'state':'ready'}
        return {'state':'resolved' if row['download_state'] is None or row['download_state']=='ready' else 'pending'}

    @app.post('/api/bot-media/{ident}/download')
    async def download_route(ident: int):
        who=await account(); row=await allowed_row(who,ident)
        if row['state']!='ready' or row['file_unique_id'] is None: raise HTTPException(404,'not found')
        if row['download_state']=='ready' and _managed_file(root,row['local_path']): return {'state':'ready'}
        async with get_pool().acquire() as conn:
            await conn.execute('''UPDATE bot_media_requests SET download_state='pending',local_path=NULL,download_updated_at=now(),download_wanted_at=now()
                WHERE id=$1 AND account_id=$2 AND state='ready' AND download_state IS DISTINCT FROM 'downloading' ''',ident,who)
        return {'state':'pending'}

    @app.post('/api/bot-media/{ident}/ping')
    async def ping_route(ident: int):
        who=await account(); await allowed_row(who,ident)
        async with get_pool().acquire() as conn:
            await conn.execute('''UPDATE bot_media_requests SET download_wanted_at=now()
                WHERE id=$1 AND account_id=$2 AND download_state IN ('pending','downloading')''',ident,who)
        return {'status':'ok'}

    @app.get('/bot-media/watch/{ident}')
    async def watch_route(ident: int):
        who=await account(); row=await allowed_row(who,ident)
        if row['state']!='ready' or not row['file_unique_id']: raise HTTPException(404,'not found')
        return HTMLResponse('''<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
            <script>(async function(){const id=%d;try{await fetch('/api/bot-media/'+id+'/download',{method:'POST'});
            for(;;){const r=await fetch('/api/bot-media/'+id,{cache:'no-store'});if(!r.ok)return;
              const s=await r.json();if(s.state==='ready'){location.replace('/bot-media/'+id);return;}
              if(s.state==='skipped')return;await fetch('/api/bot-media/'+id+'/ping',{method:'POST'});
              await new Promise(resolve=>setTimeout(resolve,2000));}}catch(_){}})()</script>''' % ident,
            headers={'Cache-Control':'private, no-store'})

    @app.get('/bot-media/{ident}')
    async def media_route(ident: int,request: Request):
        who=await account(); row=await allowed_row(who,ident)
        path=_managed_file(root,row['local_path']) if row['download_state']=='ready' else None
        if not path: raise HTTPException(404,'not found')
        async with get_pool().acquire() as conn:
            await conn.execute('UPDATE bot_media_requests SET local_accessed_at=now() WHERE id=$1 AND account_id=$2',ident,who)
        mime=(row['mime_type'] or '').lower()
        safe=mime in ('video/mp4','video/webm','video/ogg')
        range_header=request.headers.get('range')
        if range_header:
            size=os.path.getsize(path)
            regular=re.fullmatch(r'bytes=(\d{1,15})-(\d{0,15})\s*',range_header)
            suffix=re.fullmatch(r'bytes=-(\d{1,15})\s*',range_header)
            if suffix and int(suffix.group(1))>0:
                start,end=max(0,size-int(suffix.group(1))),size-1
            elif regular:
                start=int(regular.group(1)); end=int(regular.group(2)) if regular.group(2) else size-1
                end=min(end,size-1)
            else:
                return Response(status_code=416,headers={'Content-Range':f'bytes */{size}'})
            if start>=size or end<start:
                return Response(status_code=416,headers={'Content-Range':f'bytes */{size}'})
            def read_range():
                with open(path,'rb') as file:
                    file.seek(start); remaining=end-start+1
                    while remaining:
                        chunk=file.read(min(65536,remaining))
                        if not chunk: break
                        remaining-=len(chunk)
                        yield chunk
            return StreamingResponse(read_range(),status_code=206,media_type=mime if safe else 'application/octet-stream',
                headers={'Content-Range':f'bytes {start}-{end}/{size}','Content-Length':str(end-start+1),
                         'Accept-Ranges':'bytes','Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff',
                         'Content-Disposition':'inline' if safe else 'attachment'})
        return FileResponse(path,media_type=mime if safe else 'application/octet-stream',filename=row['file_name'] or 'video.mp4',
                            content_disposition_type='inline' if safe else 'attachment',
                            headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff','Accept-Ranges':'bytes'})
