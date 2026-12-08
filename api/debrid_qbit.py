"""Authenticated qBittorrent-compatible facade for local Debrid jobs.

This router is deliberately not mounted until the provider and download
workers are wired. It never implements peer connections or manual UI.
"""
import asyncio
import hashlib
import hmac
import secrets
import time
from fastapi import APIRouter,Request
from fastapi.responses import JSONResponse,PlainTextResponse
from starlette.datastructures import UploadFile
from starlette.requests import Request as StarletteRequest
from urllib.parse import urlsplit
import debrid_identity
import debrid_config
import debrid_jobs
import debrid_storage
import debrid_view

MAX_BODY=8_100_000
MAX_ITEMS=10
SESSION_SECONDS=12*3600


def router(pool,settings,download_root):
    api=APIRouter(prefix='/debrid/api/v2')
    sessions={}
    failures={}

    async def config():
        cfg=await settings()
        if not isinstance(cfg,dict): return None
        user,password=cfg.get('username'),cfg.get('password')
        if not isinstance(user,str) or not user or not isinstance(password,str) or not password: return None
        generation=hashlib.sha256((user+'\0'+password).encode()).digest()
        return user,password,generation

    async def authenticated(request):
        cfg=await config()
        token=request.cookies.get('SID','')
        if cfg is None or not token or len(token)>128: return False
        entry=sessions.get(hashlib.sha256(token.encode()).digest())
        return bool(entry and entry[0]>time.monotonic() and hmac.compare_digest(entry[1],cfg[2]))

    async def current_bindings(enabled_only=True):
        cfg=await settings()
        accounts=debrid_config.active(cfg) if enabled_only else debrid_config.known(cfg)
        return [account['binding'] for account in accounts]

    async def limited_form(request):
        length=request.headers.get('content-length')
        if length:
            try:
                if int(length)<0 or int(length)>MAX_BODY: raise ValueError('body too large')
            except ValueError: raise ValueError('invalid length') from None
        chunks=[]; size=0
        async for chunk in request.stream():
            size+=len(chunk)
            if size>MAX_BODY: raise ValueError('body too large')
            chunks.append(chunk)
        data=b''.join(chunks); sent=False
        async def receive():
            nonlocal sent
            if sent: return {'type':'http.disconnect'}
            sent=True
            return {'type':'http.request','body':data,'more_body':False}
        return await StarletteRequest(request.scope,receive).form(max_files=MAX_ITEMS,max_fields=40)

    def same_origin(request):
        origin=request.headers.get('origin')
        if not origin: return True
        try: parsed=urlsplit(origin)
        except ValueError: return False
        return (parsed.scheme in ('http','https') and not parsed.username and not parsed.password
                and parsed.netloc.lower()==request.headers.get('host','').lower())

    @api.post('/auth/login')
    async def login(request:Request):
        if not same_origin(request): return PlainTextResponse('Fails.',status_code=403)
        cfg=await config()
        if cfg is None: return PlainTextResponse('Fails.',status_code=403)
        who=request.client.host if request.client else 'unknown'
        now=time.monotonic()
        failures[who]=[t for t in failures.get(who,[]) if now-t<60]
        if len(failures[who])>=10: return PlainTextResponse('Fails.',status_code=429)
        if len(failures)>4096:
            for key in list(failures):
                if not any(now-t<60 for t in failures[key]): failures.pop(key,None)
            if len(failures)>4096: return PlainTextResponse('Fails.',status_code=429)
        try: form=await limited_form(request)
        except Exception: return PlainTextResponse('Fails.',status_code=400)
        try: user,password=form.get('username'),form.get('password')
        finally: await form.close()
        if not isinstance(user,str) or not isinstance(password,str) or len(user)>1024 or len(password)>1024:
            failures[who].append(now)
            return PlainTextResponse('Fails.',status_code=403)
        good_user=hmac.compare_digest(hashlib.sha256(user.encode()).digest(),hashlib.sha256(cfg[0].encode()).digest())
        good_password=hmac.compare_digest(hashlib.sha256(password.encode()).digest(),hashlib.sha256(cfg[1].encode()).digest())
        if not (good_user & good_password):
            failures[who].append(now)
            return PlainTextResponse('Fails.',status_code=403)
        failures.pop(who,None)
        for key,(expires,_) in list(sessions.items()):
            if expires<=now: sessions.pop(key,None)
        if len(sessions)>=1024: return PlainTextResponse('Fails.',status_code=429)
        token=secrets.token_urlsafe(32)
        sessions[hashlib.sha256(token.encode()).digest()]=(now+SESSION_SECONDS,cfg[2])
        response=PlainTextResponse('Ok.')
        response.set_cookie('SID',token,max_age=SESSION_SECONDS,httponly=True,samesite='strict',secure=request.url.scheme=='https',path='/debrid/')
        return response

    @api.get('/app/version')
    async def version(request:Request):
        if not await authenticated(request): return PlainTextResponse('Forbidden',status_code=403)
        return PlainTextResponse('v4.6.7')

    @api.get('/app/webapiVersion')
    async def api_version(request:Request):
        # Sonarr probes this endpoint before it logs in, to choose its API.
        if await config() is None: return PlainTextResponse('Not Found',status_code=404)
        return PlainTextResponse('2.8.19')

    @api.get('/app/preferences')
    async def preferences(request:Request):
        if not await authenticated(request): return PlainTextResponse('Forbidden',status_code=403)
        # The dht flag permits trackerless magnet submission in *arr; this
        # facade never implements DHT or opens a peer connection.
        return JSONResponse({'save_path':download_root,'queueing_enabled':True,'dht':True,
            'max_ratio_enabled':False,'max_ratio':-1,'max_ratio_act':0,
            'max_seeding_time_enabled':False,'max_seeding_time':-1,
            'max_inactive_seeding_time_enabled':False,'max_inactive_seeding_time':-1})

    @api.get('/torrents/categories')
    async def categories(request:Request):
        if not await authenticated(request): return PlainTextResponse('Forbidden',status_code=403)
        async with pool().acquire() as conn:
            rows=await conn.fetch('SELECT name FROM debrid_categories ORDER BY name')
        return JSONResponse({row['name']:{'name':row['name'],'savePath':''} for row in rows})

    @api.post('/torrents/createCategory')
    async def create_category(request:Request):
        if not same_origin(request) or not await authenticated(request): return PlainTextResponse('Forbidden',status_code=403)
        try:
            form=await limited_form(request)
            try: name=debrid_jobs._label(form.get('category'),100)
            finally: await form.close()
            if not name: raise ValueError('invalid category')
            async with pool().acquire() as conn:
                await conn.execute('INSERT INTO debrid_categories(name) VALUES($1) ON CONFLICT DO NOTHING',name)
        except Exception: return PlainTextResponse('Bad Request',status_code=400)
        return PlainTextResponse('')

    @api.get('/torrents/properties')
    async def properties(request:Request,hash:str=''):
        if not await authenticated(request): return PlainTextResponse('Forbidden',status_code=403)
        h=hash.lower()
        if len(h)!=40 or any(c not in '0123456789abcdef' for c in h): return PlainTextResponse('Not Found',status_code=404)
        try: bindings=await current_bindings(False)
        except ValueError: return PlainTextResponse('Forbidden',status_code=403)
        providers=[item[0] for item in bindings]; fingerprints=[item[1] for item in bindings]
        async with pool().acquire() as conn:
            row=await conn.fetchrow("""SELECT total_bytes FROM debrid_jobs WHERE info_hash=$1 AND state<>'deleted'
                AND EXISTS(SELECT 1 FROM unnest($2::text[],$3::text[]) p(provider,fingerprint)
                  WHERE p.provider=debrid_jobs.provider AND p.fingerprint=debrid_jobs.account_fingerprint)""",h,providers,fingerprints)
        if not row: return PlainTextResponse('Not Found',status_code=404)
        return JSONResponse({'save_path':download_root,'seeding_time':0,'total_size':row['total_bytes'] or 0,
                             'dl_limit':-1,'up_limit':-1})

    @api.post('/torrents/delete')
    async def delete(request:Request):
        if not same_origin(request) or not await authenticated(request): return PlainTextResponse('Forbidden',status_code=403)
        try:
            form=await limited_form(request)
            try:
                raw=form.get('hashes'); delete_files=form.get('deleteFiles','false')
            finally: await form.close()
            if not isinstance(raw,str) or not isinstance(delete_files,str): raise ValueError('invalid deletion')
            hashes=raw.lower().split('|')
            if not 1<=len(hashes)<=200 or any(len(h)!=40 or any(c not in '0123456789abcdef' for c in h) for h in hashes):
                raise ValueError('invalid hash')
            if delete_files not in ('true','false'): raise ValueError('invalid deletion')
            bindings=await current_bindings(False)
            providers=[item[0] for item in bindings]; fingerprints=[item[1] for item in bindings]
            async with pool().acquire() as conn,conn.transaction():
                rows=await conn.fetch('''SELECT info_hash,state FROM debrid_jobs WHERE info_hash=ANY($1::text[])
                    AND EXISTS(SELECT 1 FROM unnest($2::text[],$3::text[]) p(provider,fingerprint)
                      WHERE p.provider=debrid_jobs.provider AND p.fingerprint=debrid_jobs.account_fingerprint) FOR UPDATE''',hashes,providers,fingerprints)
                if any(row['state'] in ('adding','checking','selecting','reconciling','downloading') for row in rows):
                    return PlainTextResponse('Busy',status_code=409)
                for row in rows:
                    if delete_files=='true': await asyncio.to_thread(debrid_storage.remove,download_root,row['info_hash'])
                    await conn.execute("""UPDATE debrid_jobs SET deleted_previous_state=CASE WHEN state='deleted'
                        THEN deleted_previous_state ELSE state END,state='deleted',updated_at=now() WHERE info_hash=$1""",row['info_hash'])
        except Exception: return PlainTextResponse('Bad Request',status_code=400)
        return PlainTextResponse('')

    @api.get('/torrents/info')
    async def info(request:Request,category:str=None,hashes:str=None):
        if not await authenticated(request): return PlainTextResponse('Forbidden',status_code=403)
        if category is not None and (len(category)>100 or any(ord(c)<32 for c in category)):
            return PlainTextResponse('Bad Request',status_code=400)
        wanted=None
        if hashes:
            wanted=hashes.lower().split('|')
            if len(wanted)>200 or any(len(h)!=40 or any(c not in '0123456789abcdef' for c in h) for h in wanted):
                return PlainTextResponse('Bad Request',status_code=400)
        try:
            cfg=await settings()
            bindings=[item['binding'] for item in debrid_config.known(cfg)]
            enabled={item['binding'] for item in debrid_config.active(cfg)}
        except ValueError: return PlainTextResponse('Forbidden',status_code=403)
        providers=[item[0] for item in bindings]; fingerprints=[item[1] for item in bindings]
        async with pool().acquire() as conn:
            rows=await conn.fetch('''SELECT info_hash,name,category,state,total_bytes,completed_bytes,content_path,created_at,finished_at,
                    provider,account_fingerprint,provider_queued,awaiting_choice,provider_progress,provider_bytes
                FROM debrid_jobs WHERE state<>'deleted' AND ($1::text IS NULL OR category=$1)
                  AND ($2::text[] IS NULL OR info_hash=ANY($2))
                  AND EXISTS(SELECT 1 FROM unnest($3::text[],$4::text[]) p(provider,fingerprint)
                    WHERE p.provider=debrid_jobs.provider AND p.fingerprint=debrid_jobs.account_fingerprint)
                  ORDER BY created_at LIMIT 500''',category,wanted,providers,fingerprints)
        output=[]
        for row in rows:
            item=dict(row)
            # held in the provider's own queue: that is waiting, not an error
            if item['state'] in ('ambiguous','reconciling') and item.get('provider_queued'): item['state']='waiting'
            # a pack for tgarr's own shelves that waits for someone to choose its files
            if item['state']=='ready' and item.get('awaiting_choice'): item['state']='paused'
            if (item.get('provider'),item.get('account_fingerprint')) not in enabled and item['state'] not in ('completed','failed','ambiguous'):
                item['state']='paused'
            output.append(debrid_view.torrent(item,download_root))
        return JSONResponse(output)

    @api.post('/torrents/add')
    async def add(request:Request):
        if not same_origin(request): return PlainTextResponse('Forbidden',status_code=403)
        if not await authenticated(request): return PlainTextResponse('Forbidden',status_code=403)
        form=None
        try:
            form=await limited_form(request)
            magnets=[]; torrents=[]
            # Paused jobs are not yet controllable from tgarr. Refuse them
            # rather than unexpectedly starting a deliberately paused grab.
            for key in ('paused','stopped'):
                value=form.get(key,'false')
                if not isinstance(value,str) or value.lower() not in ('false','0',''):
                    raise ValueError('paused submission is unsupported')
            for value in form.getlist('urls'):
                if not isinstance(value,str): raise ValueError('invalid urls')
                magnets.extend(x.strip() for x in value.splitlines() if x.strip())
            for value in form.getlist('torrents'):
                if not isinstance(value,UploadFile): raise ValueError('invalid torrent')
                data=await value.read(debrid_identity.MAX_TORRENT_BYTES+1)
                debrid_identity.torrent_hash(data); torrents.append(data)
            if not 1<=len(magnets)+len(torrents)<=MAX_ITEMS: raise ValueError('invalid item count')
            for magnet in magnets: debrid_identity.magnet_hash(magnet)
            category=form.get('category'); name=form.get('rename')
            if category is not None and not isinstance(category,str): raise ValueError('invalid category')
            if name is not None and not isinstance(name,str): raise ValueError('invalid name')
            bindings=await current_bindings()
            if not bindings: raise ValueError('no active providers')
            async with pool().acquire() as conn,conn.transaction():
                for magnet in magnets:
                    h=debrid_identity.magnet_hash(magnet); binding=bindings[int(h[:16],16)%len(bindings)]
                    await debrid_jobs.enqueue(conn,magnet=magnet,category=category,name=name,binding=binding,allowed_bindings=bindings)
                for torrent in torrents:
                    h=debrid_identity.torrent_hash(torrent); binding=bindings[int(h[:16],16)%len(bindings)]
                    await debrid_jobs.enqueue(conn,torrent=torrent,category=category,name=name,binding=binding,allowed_bindings=bindings)
        except Exception:
            return PlainTextResponse('Fails.',status_code=400)
        finally:
            if form is not None: await form.close()
        return PlainTextResponse('Ok.')
    return api
