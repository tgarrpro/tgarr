"""User-requested downloads of account-local bot replies; never federated."""
import asyncio
import os
import tempfile
import re
import shutil
import hashlib
import stat
import bot_media
import bot_direct_local

CHECK_SECONDS=15


class TransferDeferred(Exception):
    value=900


def _named_episode_file(filename,canonical,season,episode):
    if not isinstance(filename,str) or not re.fullmatch(r'(?:ep(?:isode)?[ ._-]*)?\d{1,4}\.(?:mkv|mp4|m4v|webm|avi|mov)',filename,re.I):
        return filename
    if not isinstance(canonical,str) or not canonical.strip() or type(season) is not int or type(episode) is not int:
        return filename
    if not 0<=season<=999 or not 1<=episode<=9999: return filename
    title=re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_',canonical).strip(' .')[:160]
    if not title: return filename
    return f'{title}.S{season:02d}E{episode:02d}{os.path.splitext(filename)[1].lower()}'


async def _arr_filename(pool,account,request_id,filename):
    if not isinstance(filename,str): return filename
    async with pool.acquire() as conn:
        row=await conn.fetchrow('''SELECT source_title,release_season,release_episode FROM bot_media_requests
            WHERE id=$1 AND account_id=$2 AND release_category='tv' ''',request_id,account)
        if not row:return filename
        explicit=bot_media._BARE_TV.fullmatch((row['source_title'] or '').strip())
        if explicit and int(explicit.group('episode'))!=row['release_episode']:return filename
        base=explicit.group('title').strip() if explicit else row['source_title']
        alias=await conn.fetchrow('''SELECT canonical_title,season FROM series_aliases
            WHERE kind='tv' AND alias_text=ANY($1::text[])
            ORDER BY CASE WHEN alias_text=$2 THEN 0 ELSE 1 END LIMIT 1''',
            [row['source_title'],base],row['source_title'])
    canonical=alias['canonical_title'] if alias else (base if explicit else None)
    season=(alias['season'] if alias and alias['season'] is not None else row['release_season'])
    return _named_episode_file(filename,canonical,season,row['release_episode'])


def _persist_for_arr(root,source,guid,filename,return_created=False):
    if not isinstance(guid,str) or not re.fullmatch('[0-9a-f-]{36}',guid): raise ValueError('invalid release')
    base=os.path.realpath(root)
    target_root=os.path.realpath(os.path.join(base,'tgarr'))
    if target_root!=os.path.join(base,'tgarr'): raise ValueError('invalid target')
    name=os.path.basename(filename or 'video.mp4').replace('\\','_').replace('\x00','')
    name=name.encode('utf-8','ignore')[:240].decode('utf-8','ignore')
    if name in ('','.','..'): name='video.mp4'
    # Sonarr uses the completed folder name as part of episode matching. A
    # bare bot GUID makes an otherwise correct SxxEyy file look unexpected.
    stem=os.path.splitext(name)[0].strip(' .').encode('utf-8','ignore')[:160].decode('utf-8','ignore') or 'video'
    directory=os.path.join(target_root,stem+'.tgarr-'+guid)
    os.makedirs(directory,mode=0o755,exist_ok=True)
    os.chmod(target_root,stat.S_IMODE(os.stat(target_root).st_mode) | 0o011)
    directory=os.path.realpath(directory)
    if directory!=os.path.join(target_root,stem+'.tgarr-'+guid): raise ValueError('invalid target')
    gid_text=os.environ.get('TGARR_ARR_GID','1000')
    if not re.fullmatch(r'\d{1,10}',gid_text) or int(gid_text)>=2**31:
        raise ValueError('invalid shared download group')
    gid=int(gid_text)
    if hasattr(os,'chown') and os.stat(directory).st_gid!=gid:
        os.chown(directory,-1,gid)
    os.chmod(directory,stat.S_IMODE(os.stat(directory).st_mode) | 0o075)
    target=os.path.join(directory,name)
    def identical(left,right):
        if os.path.getsize(left)!=os.path.getsize(right): return False
        def digest(path):
            h=hashlib.sha256()
            with open(path,'rb') as stream:
                for block in iter(lambda:stream.read(1024*1024),b''): h.update(block)
            return h.digest()
        return digest(left)==digest(right)
    created=False
    try:
        os.link(source,target)
        created=True
    except FileExistsError:
        if os.path.islink(target) or not (os.path.samefile(source,target) or identical(source,target)): raise
    except OSError:
        fd,temporary=tempfile.mkstemp(prefix='.tgarr-copy-',dir=directory)
        try:
            with os.fdopen(fd,'wb') as dst,open(source,'rb') as src: shutil.copyfileobj(src,dst,1024*1024)
            try:
                os.link(temporary,target)
                created=True
            except FileExistsError:
                if os.path.islink(target) or not identical(temporary,target): raise
        finally:
            try: os.unlink(temporary)
            except OSError: pass
    os.chmod(target,stat.S_IMODE(os.stat(target).st_mode) | 0o044)
    return (target,created) if return_created else target


def _remove_new_arr_output(root,path,guid):
    """Remove only a file this attempt just created in its own job folder."""
    if not isinstance(path,str) or not isinstance(guid,str) or not re.fullmatch('[0-9a-f-]{36}',guid): return
    base=os.path.realpath(root)
    target_root=os.path.join(base,'tgarr')
    parent=os.path.realpath(os.path.dirname(path))
    name=os.path.basename(parent)
    if (os.path.dirname(parent)!=target_root or not (name=='bot-'+guid or name.endswith('.tgarr-'+guid))
            or os.path.islink(path)): return
    try: os.unlink(path)
    except OSError: pass

def _cleanup_working_path(root,relative):
    if not isinstance(relative,str): return
    base=os.path.realpath(root); path=os.path.realpath(os.path.join(base,relative)); directory=os.path.dirname(path)
    if (os.path.dirname(directory)!=base or not os.path.basename(directory).startswith('.tgarr-bot-')
            or os.path.basename(path)!='media.part'): return
    for item in (path,path+'.temp',os.path.join(directory,'media')):
        try: os.unlink(item)
        except OSError: pass
    try: os.rmdir(directory)
    except OSError: pass


async def request(conn,account,request_id):
    if (type(account) is not int or not 0<account<2**63 or type(request_id) is not int or not 0<request_id<2**63):
        raise ValueError('invalid media request')
    return await conn.fetchval(f'''UPDATE bot_media_requests r SET download_state=CASE WHEN r.download_state='ready'
        THEN 'ready' ELSE 'pending' END,download_updated_at=now(),download_wanted_at=now()
        WHERE r.id=$1 AND r.account_id=$2 AND r.state='ready' AND r.file_unique_id IS NOT NULL
          AND ((NOT r.direct_origin AND NOT r.mirror_origin) OR {bot_direct_local.eligible_sql('r')})
          AND EXISTS(SELECT 1 FROM bot_index_bots b JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id
            WHERE b.bot_id=r.bot_id AND b.verified AND b.health='live' AND s.account_id=r.account_id)
        RETURNING r.id''',request_id,account)


async def _use_cached_for_arr(pool,account,root):
    async with pool.acquire() as conn:
        async with conn.transaction():
            row=await conn.fetchrow(f'''SELECT r.id,r.local_path,r.file_size,r.file_name,r.release_guid
                FROM bot_arr_jobs j JOIN bot_media_requests r ON r.id=j.request_id AND r.account_id=j.account_id
                JOIN bot_index_bots b ON b.bot_id=r.bot_id AND b.verified AND b.health='live'
                  AND b.health_generation=r.verified_bot_generation
                JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id AND sub.account_id=r.account_id
                WHERE j.account_id=$1 AND j.state='pending' AND r.state='ready' AND r.download_state='ready'
                  AND r.download_persistent AND j.release_guid=r.release_guid
                  AND (EXISTS(SELECT 1 FROM bot_index_origins o JOIN bot_index_public_sources p
                    ON p.bot_id=o.bot_id AND p.chat_id=o.chat_id AND p.sender_id=o.sender_id
                    WHERE o.bot_id=r.bot_id AND o.start_payload=r.start_payload AND o.chat_id=r.verified_chat_id
                      AND o.sender_id=r.verified_sender_id AND o.message_id=r.verified_message_id
                      AND p.source_generation=r.verified_source_generation) OR {bot_direct_local.eligible_sql('r')})
                ORDER BY j.requested_at LIMIT 1 FOR UPDATE OF j,r SKIP LOCKED''',account)
            if not row:
                await conn.execute(f'''UPDATE bot_arr_jobs j SET state='failed',finished_at=now()
                    FROM bot_media_requests r WHERE j.request_id=r.id AND j.account_id=$1 AND j.state='pending'
                      AND r.download_state='ready' AND NOT EXISTS(SELECT 1 FROM bot_index_bots b
                        JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id AND sub.account_id=r.account_id
                        JOIN bot_index_origins o ON o.bot_id=b.bot_id AND o.start_payload=r.start_payload
                        JOIN bot_index_public_sources p ON p.bot_id=o.bot_id AND p.chat_id=o.chat_id AND p.sender_id=o.sender_id
                        WHERE b.bot_id=r.bot_id AND b.verified AND b.health='live' AND b.health_generation=r.verified_bot_generation
                          AND o.chat_id=r.verified_chat_id AND o.sender_id=r.verified_sender_id AND o.message_id=r.verified_message_id
                          AND p.source_generation=r.verified_source_generation) AND NOT {bot_direct_local.eligible_sql('r')}''',account)
                return False
            await conn.execute("UPDATE bot_arr_jobs SET state='downloading' WHERE request_id=$1",row['id'])
    base=os.path.realpath(root)
    path=os.path.realpath(os.path.join(base,row['local_path'] or ''))
    parent=os.path.dirname(path)
    valid=(os.path.dirname(parent)==base and os.path.basename(parent).startswith('.tgarr-bot-')
           and os.path.basename(path)=='media' and os.path.isfile(path)
           and (row['file_size'] is None or os.path.getsize(path)==row['file_size']))
    if not valid:
        async with pool.acquire() as conn,conn.transaction():
            await conn.execute("UPDATE bot_arr_jobs SET state='pending' WHERE request_id=$1 AND state='downloading'",row['id'])
            await conn.execute("UPDATE bot_media_requests SET download_state='pending',local_path=NULL WHERE id=$1 AND account_id=$2",row['id'],account)
        return True
    output=None; output_created=False
    try:
        filename=await _arr_filename(pool,account,row['id'],row['file_name'])
        output,output_created=_persist_for_arr(base,path,row['release_guid'],filename,return_created=True)
        async with pool.acquire() as conn:
            confirmed=await conn.fetchval(f'''UPDATE bot_arr_jobs j SET state='completed',output_path=$2,bytes_done=$3,finished_at=now()
                FROM bot_media_requests r WHERE j.request_id=r.id AND j.request_id=$1 AND j.account_id=$4 AND j.state='downloading'
                  AND r.state='ready' AND r.download_state='ready' AND r.download_persistent
                  AND (EXISTS(SELECT 1 FROM bot_index_bots b JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id AND sub.account_id=r.account_id
                    JOIN bot_index_origins o ON o.bot_id=b.bot_id AND o.start_payload=r.start_payload
                    JOIN bot_index_public_sources p ON p.bot_id=o.bot_id AND p.chat_id=o.chat_id AND p.sender_id=o.sender_id
                    WHERE b.bot_id=r.bot_id AND b.verified AND b.health='live' AND b.health_generation=r.verified_bot_generation
                      AND o.chat_id=r.verified_chat_id AND o.sender_id=r.verified_sender_id AND o.message_id=r.verified_message_id
                      AND p.source_generation=r.verified_source_generation) OR {bot_direct_local.eligible_sql('r')})
                RETURNING j.request_id''',row['id'],output,os.path.getsize(output),account)
            if not confirmed: raise ValueError('subscription changed')
    except Exception:
        if output_created: _remove_new_arr_output(base,output,row['release_guid'])
        async with pool.acquire() as conn:
            await conn.execute("UPDATE bot_arr_jobs SET state='failed',finished_at=now() WHERE request_id=$1 AND state='downloading'",row['id'])
    return True


async def run_once(pool,client,limited_call,account,root='/downloads',resolve=bot_media.resolve,
                   transfer_guard=None,transfer_empty=None,stream=None):
    if await _use_cached_for_arr(pool,account,root): return True
    async with pool.acquire() as conn:
        async with conn.transaction():
            row=await conn.fetchrow(f'''SELECT r.id,r.bot_id,r.reply_message_id,r.file_unique_id,r.file_name,r.file_size,
                    r.download_persistent,r.release_guid,r.start_payload,r.source_title,b.username
                FROM bot_media_requests r JOIN bot_index_bots b ON b.bot_id=r.bot_id AND b.verified AND b.health='live'
                JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id AND s.account_id=r.account_id
                WHERE r.account_id=$1 AND r.state='ready' AND r.download_state='pending'
                  AND (r.download_retry_after IS NULL OR r.download_retry_after<=now())
                  AND (r.download_persistent OR r.download_wanted_at>now()-interval '2 minutes')
                  AND ((NOT r.direct_origin AND NOT r.mirror_origin) OR {bot_direct_local.eligible_sql('r')})
                  AND (NOT r.download_persistent OR (b.health_generation=r.verified_bot_generation AND (EXISTS(
                    SELECT 1 FROM bot_index_origins o JOIN bot_index_public_sources p
                      ON p.bot_id=o.bot_id AND p.chat_id=o.chat_id AND p.sender_id=o.sender_id
                    WHERE o.bot_id=r.bot_id AND o.start_payload=r.start_payload AND o.chat_id=r.verified_chat_id
                      AND o.sender_id=r.verified_sender_id AND o.message_id=r.verified_message_id
                      AND p.source_generation=r.verified_source_generation) OR {bot_direct_local.eligible_sql('r')})))
                ORDER BY r.id LIMIT 1 FOR UPDATE OF r SKIP LOCKED''',account)
            if not row:
                await conn.execute(f'''UPDATE bot_media_requests r SET download_state='skipped',download_updated_at=now()
                    WHERE r.account_id=$1 AND r.download_state='pending' AND
                      ((NOT r.download_persistent AND (r.download_wanted_at IS NULL OR r.download_wanted_at<=now()-interval '2 minutes'))
                       OR NOT EXISTS(SELECT 1 FROM bot_index_bots b JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id
                         WHERE b.bot_id=r.bot_id AND b.verified AND b.health='live' AND s.account_id=r.account_id)
                       OR (r.direct_origin AND NOT (CASE WHEN r.state IN ('pending','running')
                             THEN {bot_direct_local.candidate_sql('r',False)} ELSE {bot_direct_local.eligible_sql('r')} END))
                       OR (r.mirror_origin AND NOT (CASE WHEN r.state IN ('pending','running')
                             THEN {bot_direct_local.mirror_candidate_sql('r')} ELSE {bot_direct_local.mirror_candidate_sql('r',True)} END))
                       OR (r.download_persistent AND r.state NOT IN ('pending','running') AND NOT EXISTS(SELECT 1 FROM bot_index_bots b JOIN bot_index_origins o ON o.bot_id=b.bot_id
                         JOIN bot_index_public_sources p ON p.bot_id=o.bot_id AND p.chat_id=o.chat_id AND p.sender_id=o.sender_id
                         WHERE b.bot_id=r.bot_id AND b.health_generation=r.verified_bot_generation AND o.start_payload=r.start_payload
                           AND o.chat_id=r.verified_chat_id AND o.sender_id=r.verified_sender_id AND o.message_id=r.verified_message_id
                           AND p.source_generation=r.verified_source_generation) AND NOT {bot_direct_local.eligible_sql('r')}))''',account)
                await conn.execute('''UPDATE bot_arr_jobs j SET state='failed',finished_at=now()
                    FROM bot_media_requests r WHERE j.request_id=r.id AND j.account_id=$1
                      AND j.state='pending' AND r.download_state='skipped' ''',account)
                return False
            await conn.execute("UPDATE bot_media_requests SET download_state='downloading',download_updated_at=now() WHERE id=$1",row['id'])
            if row['download_persistent']:
                await conn.execute("UPDATE bot_arr_jobs SET state='downloading' WHERE request_id=$1 AND state='pending'",row['id'])
    temp_dir=None; path=None; output=None; output_created=False
    try:
        me=await limited_call('get_me',client.get_me,wait=False,user=True)
        if getattr(me,'id',None)!=account: raise ValueError('account changed')
        def matches(message):
            media=bot_media._media(message) if message else None
            return (getattr(getattr(message,'chat',None),'id',None)==row['bot_id']
                and getattr(getattr(message,'from_user',None),'id',None)==row['bot_id']
                and media is not None and getattr(media,'file_unique_id',None)==row['file_unique_id'])
        try:
            message=await limited_call('get_messages',lambda:client.get_messages(row['bot_id'],row['reply_message_id']),wait=False,user=True)
        except Exception as error:
            if type(error).__name__ in ('FloodWait','DailyBudgetExhausted'):
                raise
            message=None
        if not matches(message):
            message=await resolve(client,limited_call,account,row['bot_id'],row['username'],row['start_payload'],
                                  expected_title=row['source_title'])
            if not matches(message) or type(getattr(message,'id',None)) is not int or not 0<message.id<2**31:
                raise ValueError('unavailable media')
            async with pool.acquire() as conn:
                updated=await conn.fetchval('''UPDATE bot_media_requests SET reply_message_id=$3 WHERE id=$1 AND account_id=$2
                    AND download_state='downloading' AND file_unique_id=$4 RETURNING id''',row['id'],account,message.id,row['file_unique_id'])
            if not updated: raise ValueError('download no longer requested')
        base=os.path.realpath(root)
        if not os.path.isdir(base): raise ValueError('download directory unavailable')
        temp_dir=tempfile.mkdtemp(prefix='.tgarr-bot-',dir=base)
        path=os.path.join(temp_dir,'media.part')
        async with pool.acquire() as conn:
            await conn.execute('''UPDATE bot_media_requests SET local_path=$2,download_updated_at=now()
                WHERE id=$1 AND account_id=$3 AND download_state='downloading' ''',row['id'],os.path.relpath(path,base),account)
        if stream:
            # The library's own download authorizes itself anew on the file's data centre for every
            # file, and that authorization is the scarcest call an account has (40 a day here): a
            # series of 84 episodes stopped at 40. The stream given here reads over one session
            # kept per data centre, authorized once, as channel downloads already do.
            media_dc=0
            async def fetch():
                with open(path,'wb') as out:
                    async for part in stream(message,bot_media._media(message)):
                        await asyncio.to_thread(out.write,part)
                return path
            task=asyncio.create_task(fetch())
        else:
            media_dc=await transfer_guard(bot_media._media(message)) if transfer_guard else 0
            task=asyncio.create_task(limited_call('download_media',lambda:client.download_media(message,file_name=path),wait=False,user=True))
        try:
            while True:
                try:
                    got=await asyncio.wait_for(asyncio.shield(task),timeout=CHECK_SECONDS)
                    break
                except asyncio.TimeoutError:
                    async with pool.acquire() as conn:
                        wanted=await conn.fetchval(f'''SELECT r.download_persistent OR r.download_wanted_at>now()-interval '2 minutes'
                            FROM bot_media_requests r JOIN bot_index_bots b ON b.bot_id=r.bot_id AND b.verified AND b.health='live'
                            JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id AND s.account_id=r.account_id
                            WHERE r.id=$1 AND r.account_id=$2 AND r.download_state='downloading'
                              AND ((NOT r.direct_origin AND NOT r.mirror_origin) OR {bot_direct_local.eligible_sql('r')})
                              AND (NOT r.download_persistent OR (b.health_generation=r.verified_bot_generation AND (EXISTS(
                                SELECT 1 FROM bot_index_origins o JOIN bot_index_public_sources p
                                  ON p.bot_id=o.bot_id AND p.chat_id=o.chat_id AND p.sender_id=o.sender_id
                                WHERE o.bot_id=r.bot_id AND o.start_payload=r.start_payload AND o.chat_id=r.verified_chat_id
                                  AND o.sender_id=r.verified_sender_id AND o.message_id=r.verified_message_id
                                  AND p.source_generation=r.verified_source_generation) OR {bot_direct_local.eligible_sql('r')})))''',row['id'],account)
                        progress_path=path+'.temp' if os.path.isfile(path+'.temp') else path
                        if row['download_persistent'] and os.path.isfile(progress_path):
                            await conn.execute('UPDATE bot_arr_jobs SET bytes_done=$2 WHERE request_id=$1 AND state=\'downloading\'',row['id'],os.path.getsize(progress_path))
                    if not wanted: raise ValueError('download no longer requested')
        finally:
            if not task.done():
                task.cancel()
                try: await task
                except asyncio.CancelledError: pass
        if not isinstance(got,str) or os.path.realpath(got)!=os.path.realpath(path) or not os.path.isfile(path):
            if media_dc and transfer_empty:
                await transfer_empty(media_dc)
                raise TransferDeferred()
            raise ValueError('download failed')
        if row['file_size'] is not None and os.path.getsize(path)!=row['file_size']:
            if media_dc and transfer_empty and os.path.getsize(path)==0:
                await transfer_empty(media_dc)
                raise TransferDeferred()
            if stream and os.path.getsize(path)==0: raise TransferDeferred()     # nothing came: later, not failed
            raise ValueError('incomplete download')
        final=os.path.join(temp_dir,'media')
        os.replace(path,final); path=final
        filename=await _arr_filename(pool,account,row['id'],row['file_name']) if row['download_persistent'] else None
        if row['download_persistent']:
            output,output_created=_persist_for_arr(base,final,row['release_guid'],filename,return_created=True)
        async with pool.acquire() as conn, conn.transaction():
            saved=await conn.fetchval(f'''UPDATE bot_media_requests r SET download_state='ready',local_path=$2,
                download_updated_at=now() WHERE r.id=$1 AND r.account_id=$3 AND r.download_state='downloading'
                  AND ((NOT r.direct_origin AND NOT r.mirror_origin) OR {bot_direct_local.eligible_sql('r')})
                  AND EXISTS(SELECT 1 FROM bot_index_bots b JOIN bot_index_subscriptions s ON s.bot_id=b.bot_id
                    WHERE b.bot_id=r.bot_id AND b.verified AND b.health='live' AND s.account_id=r.account_id
                      AND (NOT r.download_persistent OR b.health_generation=r.verified_bot_generation))
                  AND (NOT r.download_persistent OR EXISTS(SELECT 1 FROM bot_index_origins o JOIN bot_index_public_sources p
                    ON p.bot_id=o.bot_id AND p.chat_id=o.chat_id AND p.sender_id=o.sender_id
                    WHERE o.bot_id=r.bot_id AND o.start_payload=r.start_payload AND o.chat_id=r.verified_chat_id
                      AND o.sender_id=r.verified_sender_id AND o.message_id=r.verified_message_id
                      AND p.source_generation=r.verified_source_generation) OR {bot_direct_local.eligible_sql('r')})
                RETURNING r.id''',row['id'],os.path.relpath(final,base),account)
            if saved and output:
                completed=await conn.fetchval('''UPDATE bot_arr_jobs SET state='completed',output_path=$2,bytes_done=$3,finished_at=now()
                    WHERE request_id=$1 AND state='downloading' RETURNING request_id''',row['id'],output,os.path.getsize(output))
                if not completed: raise ValueError('download cancelled')
        if saved: return True
        raise ValueError('subscription changed')
    except Exception as error:
        if output_created: _remove_new_arr_output(base,output,row['release_guid'])
        throttled=isinstance(error,TransferDeferred) or type(error).__name__ in ('FloodWait','DailyBudgetExhausted')
        delay=max(60,min(604800,int(getattr(error,'value',0) or 900)+5)) if throttled else 0
        async with pool.acquire() as conn, conn.transaction():
            if throttled and row['download_persistent']:
                changed=await conn.fetchval("""UPDATE bot_media_requests SET download_state='pending',local_path=NULL,
                    download_updated_at=now(),download_retry_after=now()+make_interval(secs=>$3)
                    WHERE id=$1 AND account_id=$2 AND download_state='downloading' AND download_persistent RETURNING id""",
                    row['id'],account,delay)
                if changed:
                    await conn.execute("UPDATE bot_arr_jobs SET state='pending',bytes_done=0 WHERE request_id=$1 AND state='downloading'",row['id'])
            else:
                await conn.execute("UPDATE bot_media_requests SET download_state='skipped',local_path=NULL,download_updated_at=now() WHERE id=$1 AND account_id=$2 AND download_state='downloading'",row['id'],account)
                await conn.execute("UPDATE bot_arr_jobs SET state='failed',finished_at=now() WHERE request_id=$1 AND state IN ('pending','downloading')",row['id'])
        if path:
            for item in (path,path+'.temp'):
                try: os.unlink(item)
                except OSError: pass
        if temp_dir:
            try: os.rmdir(temp_dir)
            except OSError: pass
        return True


async def worker(pool,client,limited_call,account,log,transfer_guard=None,transfer_empty=None,stream=None):
    async with pool.acquire() as conn:
        interrupted=await conn.fetch("SELECT local_path FROM bot_media_requests WHERE account_id=$1 AND download_state='downloading'",account)
        for row in interrupted: _cleanup_working_path('/downloads',row['local_path'])
        await conn.execute("UPDATE bot_media_requests SET download_state='pending',local_path=NULL,download_updated_at=now() WHERE account_id=$1 AND download_state='downloading'",account)
    while True:
        try:
            if not await run_once(pool,client,limited_call,account,transfer_guard=transfer_guard,
                                  transfer_empty=transfer_empty,stream=stream): await asyncio.sleep(2)
        except Exception as e:
            log.info('[bot-media] download deferred: %s',str(e)[:160])
            await asyncio.sleep(30)
