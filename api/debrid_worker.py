"""Bounded, local Debrid provider submission; no torrent peer protocol."""
import asyncio
import functools
import hashlib
import json
import logging
import threading
import debrid_jobs
import debrid_library
import debrid_config
import debrid_manifest
import debrid_storage
import debrid_transfer
from debrid_real import ProviderError

log=logging.getLogger('tgarr')


async def submit_once(pool,provider,binding=None):
    async with pool.acquire() as conn:
        job=await debrid_jobs.claim(conn,binding)
    if not job: return 'idle'
    info_hash=job['info_hash']
    try:
        if job['magnet'] is not None:
            provider_id=await provider.add_magnet(job['magnet'])
        else:
            provider_id=await provider.add_torrent(bytes(job['torrent']))
        async with pool.acquire() as conn:
            if await debrid_jobs.provider_added(conn,info_hash,provider_id): return 'waiting'
        return 'ambiguous'
    except ProviderError as error:
        if error.status==429:
            try: seconds=max(60,min(86400,int(error.retry_after or 900)))
            except (TypeError,ValueError): seconds=900
            outcome='pending'
        elif error.status in (400,401,403,404,422):
            if binding is not None:
                async with pool.acquire() as conn:
                    available=[item['binding'] for item in debrid_config.active(await debrid_config.load_all(conn))]
                    result=await debrid_jobs.reject_and_reassign(conn,info_hash,binding,available)
                return result or 'stale'
            outcome='failed'; seconds=None
        else:
            # A timeout or server error may occur after the provider accepted
            # the add: never submit the same torrent again automatically.
            outcome='ambiguous'; seconds=None
        async with pool.acquire() as conn:
            # 'QUEUED': the provider took it into its own queue, with no job number yet
            await debrid_jobs.add_outcome(conn,info_hash,outcome,seconds,queued=outcome=='ambiguous' and error.code=='QUEUED')
        return outcome
    except Exception:
        async with pool.acquire() as conn:
            await debrid_jobs.add_outcome(conn,info_hash,'ambiguous')
        return 'ambiguous'


async def reconcile_once(pool,provider,binding=None):
    """Adopt one uniquely confirmed existing provider job; never retry an add."""
    async with pool.acquire() as conn:
        job=await debrid_jobs.claim_ambiguous(conn,binding)
    if not job: return 'idle'
    info_hash=job['info_hash']; matches=set(); complete=False; absent=False; queued=False
    try:
        # Offset pages can shift as the user's provider jobs change.  Only a
        # single complete page can establish uniqueness without a snapshot.
        rows=await provider.torrents(offset=0,limit=100)
        if not isinstance(rows,list) or len(rows)>100: raise ValueError('invalid provider page')
        for row in rows:
            if isinstance(row,dict) and str(row.get('hash','')).lower()==info_hash:
                ident=row.get('id')
                if isinstance(ident,str) and debrid_jobs._ID.fullmatch(ident): matches.add(ident)
        complete=len(rows)<100
        if complete and len(matches)==1:
            ident=next(iter(matches))
            info=await provider.info(ident,info_hash)
            debrid_manifest.parse_info(info,ident,info_hash)
            async with pool.acquire() as conn:
                return await debrid_jobs.reconcile_result(conn,info_hash,ident) or 'ambiguous'
        # A provider that queues what its download slots cannot take says so in a list of its
        # own. A job in it has arrived; it only has no number until the provider starts it.
        waiting=getattr(provider,'queued',None)
        if waiting is not None:
            held=await waiting()
            if not isinstance(held,list) or len(held)>1000: raise ValueError('invalid provider queue')
            queued=info_hash in held
        # The whole list (and the queue) was read and the hash is in neither: the add did not arrive.
        absent=complete and not matches and not queued
    except Exception:
        absent=False; queued=False
    async with pool.acquire() as conn:
        state=await debrid_jobs.reconcile_result(conn,info_hash,absent=absent,queued=queued and not matches) or 'ambiguous'
    if state=='failed':
        log.warning('[debrid] %s: could not tell whether the provider took the job; given up - add it again to retry',info_hash[:8])
    return state


async def poll_once(pool,provider,binding=None):
    """Inspect one provider job; only mark ready after provider completion."""
    async with pool.acquire() as conn:
        job=await debrid_jobs.claim_poll(conn,binding)
    if not job: return 'idle'
    info_hash,provider_id=job['info_hash'],job['provider_id']
    name=None
    async def finish(state,seconds=None,total=None):
        async with pool.acquire() as conn:
            return await debrid_jobs.poll_outcome(conn,info_hash,provider_id,state,seconds,total,name) or 'stale'
    try:
        raw=await provider.info(provider_id,info_hash)
        manifest=debrid_manifest.parse_info(raw,provider_id,info_hash)
        name=manifest['name']
        state=manifest['status']; files=manifest['files']
        if manifest['progress'] is not None and state not in ('downloaded','magnet_error','error','virus','dead'):
            async with pool.acquire() as conn:
                size=manifest['size'] or sum(f['size'] for f in files if f['selected']) or sum(f['size'] for f in files)
                await debrid_jobs.note_progress(conn,info_hash,provider_id,manifest['progress'],
                                                size if 0<size<2**63 else None,manifest['stalled'])
        if state in ('magnet_error','error','virus','dead'):
            # what failed at the provider holds a download slot there until it is taken off; adding the
            # job again starts a new one at the provider and never uses this one
            remove=getattr(provider,'remove',None)
            if remove is not None:
                try: await remove(provider_id)
                except Exception: pass
            log.warning('[debrid] %s: the provider says this download failed (%s); given up and taken off the '
                        'provider so its slot is free - add it again to retry, or add another release',info_hash[:8],state)
            return await finish('failed')
        if state=='waiting_files_selection':
            if not files: return await finish('waiting',300)
            total=sum(f['size'] for f in files)
            if total>=2**63: return await finish('failed')
            async with pool.acquire() as conn:
                if not await debrid_jobs.begin_select(conn,info_hash,provider_id): return 'stale'
            await provider.select_files(provider_id,[f['id'] for f in files])
            return await finish('waiting',60,total)
        if state=='downloaded':
            if not files or not any(f['selected'] for f in files): return await finish('waiting',300)
            total=sum(f['size'] for f in files if f['selected'])
            if total>=2**63: return await finish('failed')
            if debrid_library.root_of(job.get('category')):
                # for tgarr's own shelves: only what a shelf can show, and a large pack waits to be chosen from
                async with pool.acquire() as conn:
                    total=await debrid_library.record(conn,info_hash,provider_id,[f for f in files if f['selected']])
                if total is None: return 'stale'
            return await finish('ready',total=total)
        delay=getattr(provider,'poll_delay',60)
        if type(delay) is not int or not 60<=delay<=86400: delay=60
        return await finish('waiting',delay)
    except ProviderError as error:
        if error.status in (400,401,403,404,422): return await finish('failed')
        try: delay=max(60,min(86400,int(error.retry_after or 300)))
        except (TypeError,ValueError): delay=300
        return await finish('waiting',delay)
    except Exception:
        # Info can be retried. Selection may have succeeded even if its reply
        # was lost; the next attempt always reads status first.
        return await finish('waiting',300)


async def reclaim_once(pool,provider,binding=None):
    """Give back one download slot that a dead torrent or a removed job is holding."""
    remove=getattr(provider,'remove',None)
    if remove is None: return 'idle'
    async with pool.acquire() as conn:
        gone=await debrid_jobs.claim_abandoned(conn,binding)
    if gone:
        try:
            await remove(gone['provider_id'])
        except Exception:
            return 'waiting'                                   # tried again in an hour
        async with pool.acquire() as conn:
            await debrid_jobs.released(conn,gone['info_hash'],gone['provider_id'])
        log.info('[debrid] %s: removed here, taken off the provider as well',gone['info_hash'][:8])
        return 'released'
    async with pool.acquire() as conn:
        job=await debrid_jobs.claim_stalled(conn,binding)
    if not job: return 'idle'
    info_hash,provider_id=job['info_hash'],job['provider_id']
    try:
        await remove(provider_id)
    except Exception:
        async with pool.acquire() as conn:
            await debrid_jobs.poll_outcome(conn,info_hash,provider_id,'waiting',3600)
        return 'waiting'
    async with pool.acquire() as conn:
        state=await debrid_jobs.poll_outcome(conn,info_hash,provider_id,'failed') or 'stale'
    log.warning('[debrid] %s: the provider got no further than %d%% in %d hours (nobody is sharing it); '
                'taken off the provider so its slot is free - add another release',
                info_hash[:8],int(job['provider_progress'] or 0),job['hours'] or 0)
    return state


class _TransferStop:
    """Combine a runner shutdown with a per-provider cancellation."""
    def __init__(self,outer):
        self.outer=outer
        self.local=threading.Event()
    def set(self): self.local.set()
    def is_set(self): return self.local.is_set() or (self.outer is not None and self.outer.is_set())


async def download_once(pool,provider,root,transfer=debrid_transfer.download,stop=None,binding=None):
    """Fetch selected provider files and publish only complete local files."""
    async with pool.acquire() as conn:
        job=await debrid_jobs.claim_download(conn,binding)
    if not job: return 'idle'
    info_hash,provider_id=job['info_hash'],job['provider_id']
    # Cancelling one provider must not stop the runner for every provider.
    # The runner's separate shutdown event is observed by the heartbeat.
    stop_event=_TransferStop(stop)
    async def finish(path=None,why=None):
        async with pool.acquire() as conn:
            state=await debrid_jobs.download_outcome(conn,info_hash,provider_id,path) or 'stale'
        if path is None and state in ('ready','failed'):
            # the reason only: links, file names and credentials never enter the log
            log.warning('[debrid] %s: download did not finish (%s); %s',info_hash[:8],why or 'stopped',
                        'given up' if state=='failed' else 'will be tried again')
        return state
    async def heartbeat():
        async def pulse():
            async with pool.acquire() as conn:
                if binding is not None:
                    active=debrid_config.active(await debrid_config.load_all(conn))
                    if binding not in [item['binding'] for item in active]: return False
                return await debrid_jobs.download_heartbeat(conn,info_hash,provider_id)
        try:
            while True:
                await asyncio.sleep(15)
                if (stop is not None and stop.is_set()) or not await asyncio.wait_for(pulse(),timeout=10):
                    stop_event.set(); return
        except asyncio.CancelledError:
            raise
        except Exception:
            stop_event.set()
    beat=asyncio.create_task(heartbeat())
    try:
        manifest=debrid_manifest.parse_info(await provider.info(provider_id,info_hash),provider_id,info_hash)
        files=[f for f in manifest['files'] if f['selected']]
        links=manifest['links']
        if manifest['status']!='downloaded' or not files or len(files)!=len(links): return await finish(why='the provider no longer lists it as ready')
        keep=debrid_library.to_fetch(job)
        if keep is not None:
            pairs=[(f,l) for f,l in zip(files,links) if f['path'] in keep]
            if len(pairs)!=len(keep): return await finish(why='the chosen files are no longer all there')
            files=[p[0] for p in pairs]; links=[p[1] for p in pairs]
        if sum(f['size'] for f in files)!=job['total_bytes']: return await finish(why='the provider reports another size')
        completed=0
        for file,link in zip(files,links):
            if stop_event.is_set(): return await finish(why='stopped')
            resolved=await provider.unrestrict(link)
            if not isinstance(resolved,dict) or resolved.get('filesize')!=file['size']:
                return await finish(why='the link is for another size')
            url=debrid_manifest.safe_link(resolved.get('download'))
            # The internal heartbeat also cancels transfers when this account
            # is unchecked, even when the caller did not supply a stop event.
            kwargs={'expected_size':file['size'],'stop':stop_event}
            fetch=functools.partial(transfer,url,**kwargs)
            resume_key=None
            if binding is not None:
                identity=json.dumps([binding[0],binding[1],provider_id,info_hash,file['path'],file['size']],
                                    separators=(',',':'),ensure_ascii=True).encode()
                resume_key=hashlib.sha256(identity).hexdigest()
            task=asyncio.create_task(asyncio.to_thread(debrid_storage.store,root,info_hash,file['path'],file['size'],fetch,stop_event,resume_key))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                stop_event.set()
                try: await task
                except Exception: pass
                raise
            completed+=file['size']
            async with pool.acquire() as conn:
                if not await debrid_jobs.download_progress(conn,info_hash,provider_id,completed): return 'stale'
        # a pack of which some files were fetched earlier stays a folder
        alone=len(files)==1 and not (job.get('fetched') if hasattr(job,'get') else None)
        path='tgarr/debrid-'+info_hash+'/' + (files[0]['path'] if alone else '')
        return await finish(path)
    except Exception as error:
        # Temporary links, response data and credentials must never enter logs.
        return await finish(why=type(error).__name__)
    finally:
        beat.cancel()
        try: await beat
        except asyncio.CancelledError: pass
