"""Single local Debrid worker, independent of the Telegram login."""
import asyncio
import logging
import threading

import debrid_config
import debrid_jobs
import debrid_worker
from debrid_real import RealDebrid
from debrid_alldebrid import AllDebrid
from debrid_torbox import TorBox
from debrid_premiumize import Premiumize

_LOCK=825013746643


async def run(pool,root):
    log=logging.getLogger('tgarr')
    while True:
        try:
            async with pool.acquire() as owner:
                locked=await owner.fetchval('SELECT pg_try_advisory_lock($1)',_LOCK)
                if locked:
                    stop=threading.Event()
                    async def heartbeat():
                        try:
                            while True:
                                await asyncio.sleep(15)
                                await asyncio.wait_for(owner.fetchval('SELECT 1'),timeout=10)
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            stop.set()
                    beat=None
                    try:
                        await debrid_jobs.ensure_schema(owner)
                        await debrid_jobs.recover(owner)
                        beat=asyncio.create_task(heartbeat())
                        while True:
                            if stop.is_set(): raise RuntimeError('worker lease lost')
                            async with pool.acquire() as conn:
                                await debrid_jobs.recover_stale_downloads(conn)
                                cfg=await debrid_config.load_all(conn)
                            providers={'real-debrid':RealDebrid,'alldebrid':AllDebrid,'torbox':TorBox,
                                       'premiumize':Premiumize}
                            accounts=debrid_config.active(cfg)
                            if not accounts:
                                await asyncio.sleep(30)
                                continue
                            results=[]
                            for account in accounts:
                                provider=providers[account['provider']](account['token']); binding=account['binding']
                                for operation in (debrid_worker.submit_once,debrid_worker.reconcile_once,debrid_worker.poll_once,debrid_worker.reclaim_once):
                                    if stop.is_set(): raise RuntimeError('worker lease lost')
                                    async with pool.acquire() as conn:
                                        current=debrid_config.active(await debrid_config.load_all(conn))
                                    if binding not in [item['binding'] for item in current]: break
                                    results.append(await operation(pool,provider,binding))
                                else:
                                    results.append(await debrid_worker.download_once(pool,provider,root,stop=stop,binding=binding))
                            await asyncio.sleep(3 if any(value!='idle' for value in results) else 30)
                    finally:
                        stop.set()
                        if beat is not None:
                            beat.cancel()
                            try: await beat
                            except asyncio.CancelledError: pass
                        if not owner.is_closed(): await owner.execute('SELECT pg_advisory_unlock($1)',_LOCK)
                else:
                    await asyncio.sleep(30)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Provider responses may contain private links; do not log them.
            log.warning('[debrid] worker paused after an internal error')
            await asyncio.sleep(60)
