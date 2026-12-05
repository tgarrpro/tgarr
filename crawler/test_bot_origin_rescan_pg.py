import asyncio
import os
import uuid

import asyncpg
import bot_origin_rescan as rescan
import bot_scan_worker


class Pool:
    def __init__(self, conn): self.conn=conn
    def acquire(self): return Acquire(self.conn)


class Acquire:
    def __init__(self, conn): self.conn=conn
    async def __aenter__(self): return self.conn
    async def __aexit__(self,*args): pass


async def main():
    conn=await asyncpg.connect(os.environ['DB_DSN'])
    schema='rescan_test_'+uuid.uuid4().hex
    await conn.execute('CREATE SCHEMA "'+schema+'"')
    try:
        await conn.execute('SET search_path TO "'+schema+'"')
        await conn.execute('''
          CREATE TABLE config(key text PRIMARY KEY,value text,updated_at timestamptz DEFAULT now());
          CREATE TABLE bot_index_subscriptions(account_id bigint,bot_id bigint,PRIMARY KEY(account_id,bot_id));
          CREATE TABLE bot_account_dialogs(account_id bigint,bot_id bigint,PRIMARY KEY(account_id,bot_id));
          CREATE TABLE bot_index_bots(bot_id bigint PRIMARY KEY,verified boolean,health text);
          CREATE TABLE bot_index_public_sources(bot_id bigint,chat_id bigint,sender_id bigint,source_scope text DEFAULT 'local',PRIMARY KEY(bot_id,chat_id,sender_id));
          CREATE TABLE bot_index_jobs(account_id bigint,chat_id bigint,sender_id bigint,status text,upper_id bigint DEFAULT 90,
            window_seen integer DEFAULT 0,boundary_second integer DEFAULT 0,window_max_date integer DEFAULT 0,
            initial_count bigint,seen bigint DEFAULT 0,updated_at timestamptz DEFAULT now(),PRIMARY KEY(account_id,chat_id,sender_id));
          CREATE TABLE bot_index_scan_watermarks(account_id bigint,chat_id bigint,sender_id bigint,upper_id bigint,PRIMARY KEY(account_id,chat_id,sender_id));
          CREATE TABLE bot_index_scan_schedule(account_id bigint,chat_id bigint,sender_id bigint,next_at timestamptz,PRIMARY KEY(account_id,chat_id,sender_id));
          CREATE TABLE downloads(status text);
          CREATE TABLE bot_media_requests(state text,download_state text);
          CREATE TABLE bot_direct_search_jobs(state text);
          CREATE TABLE bot_direct_harvest_jobs(state text);
          CREATE TABLE bot_index_resources(bot_id bigint,start_payload text,health text,PRIMARY KEY(bot_id,start_payload));
          CREATE TABLE bot_index_origins(bot_id bigint,start_payload text,chat_id bigint,sender_id bigint,observed_title text);
          INSERT INTO bot_index_subscriptions VALUES(1,7),(1,8);
          INSERT INTO bot_account_dialogs VALUES(1,7);
          INSERT INTO bot_index_bots VALUES(7,true,'live'),(8,true,'live');
          INSERT INTO bot_index_public_sources(bot_id,chat_id,sender_id) VALUES(7,-100,8),(7,-101,8);
          INSERT INTO bot_index_resources VALUES(7,'missing','unknown'),(7,'known','unknown'),(8,'not-in-dialogs','unknown');
          INSERT INTO bot_index_origins VALUES(7,'missing',-100,8,NULL),(7,'known',-101,8,'Known title'),
            (8,'not-in-dialogs',-101,8,NULL);
          INSERT INTO bot_index_scan_watermarks VALUES(1,-100,8,90),(1,-101,8,100);
          INSERT INTO bot_index_jobs(account_id,chat_id,sender_id,status) VALUES(1,-100,8,'running')''')
        await rescan.ensure_schema(conn)
        assert not await rescan.prepare(conn,1,7,-100,8)  # local evidence pass is unfinished
        await conn.execute("INSERT INTO config(key,value) VALUES('bot_origin_title_backfill_completed','1')")
        assert not await rescan.prepare(conn,1,7,-100,8)  # active scan is never interrupted
        await conn.execute("UPDATE bot_index_jobs SET status='complete' WHERE chat_id=-100")
        assert await rescan.prepare(conn,1,7,-100,8)
        assert not await conn.fetchval('SELECT 1 FROM bot_index_scan_watermarks WHERE chat_id=-100')
        assert not await conn.fetchval('SELECT 1 FROM bot_index_jobs WHERE chat_id=-100')
        await conn.execute('INSERT INTO bot_index_scan_watermarks VALUES(1,-100,8,91)')
        assert not await rescan.prepare(conn,1,7,-100,8)  # once per source
        assert await conn.fetchval('SELECT upper_id FROM bot_index_scan_watermarks WHERE chat_id=-100')==91
        assert not await rescan.prepare(conn,1,7,-101,8)  # complete titles do not cause a re-scan
        assert await conn.fetchval('SELECT upper_id FROM bot_index_scan_watermarks WHERE chat_id=-101')==100
        await conn.execute('''INSERT INTO config(key,value) VALUES('instance_uuid','test-instance');
          INSERT INTO bot_index_public_sources(bot_id,chat_id,sender_id) VALUES(7,-102,8);
          INSERT INTO bot_index_origins VALUES(7,'missing',-102,8,NULL);
          INSERT INTO bot_index_scan_watermarks VALUES(1,-102,8,110);
          INSERT INTO bot_index_scan_schedule VALUES(1,-100,8,now()+interval '1 day'),(1,-101,8,now()+interval '1 day')''')
        calls=[]
        async def scan(pool,client,limited,account,bot,chat,sender):
            calls.append((account,bot,chat,sender))
            assert not await conn.fetchval('SELECT 1 FROM bot_index_scan_watermarks WHERE chat_id=-102')
            return 'empty'
        await conn.execute("INSERT INTO downloads VALUES('downloading')")
        assert await bot_scan_worker.run_once(Pool(conn),None,None,None,0,1,scan=scan,coordination=False)=='busy'
        assert not calls
        assert await conn.fetchval('SELECT upper_id FROM bot_index_scan_watermarks WHERE chat_id=-102')==110
        await conn.execute('DELETE FROM downloads')
        await conn.execute("CREATE TABLE debrid_jobs(state text); INSERT INTO debrid_jobs VALUES('downloading')")
        assert await bot_scan_worker.run_once(Pool(conn),None,None,None,0,1,scan=scan,coordination=False)=='busy'
        await conn.execute('DROP TABLE debrid_jobs')  # optional service may not be initialized yet
        assert await bot_scan_worker.run_once(Pool(conn),None,None,None,0,1,scan=scan,coordination=False)=='empty'
        assert calls==[(1,7,-102,8)]
        await conn.execute('''INSERT INTO bot_index_jobs(account_id,chat_id,sender_id,status,window_seen,boundary_second,
            initial_count,seen,updated_at) VALUES(1,-102,8,'partial',9998,1700000000,55800,9998,now()-interval '6 minutes');
          UPDATE bot_index_scan_schedule SET next_at=now()+interval '1 hour' WHERE chat_id=-102''')
        assert await bot_scan_worker.run_once(Pool(conn),None,None,None,0,1,scan=scan,coordination=False)=='empty'
        assert calls==[(1,7,-102,8),(1,7,-102,8)]
        await conn.execute('DELETE FROM bot_index_subscriptions WHERE account_id=1 AND bot_id=7')
        await conn.execute('DELETE FROM bot_origin_title_rescans WHERE chat_id=-100')
        assert not await rescan.prepare(conn,1,7,-100,8)
        assert await conn.fetchval('SELECT upper_id FROM bot_index_scan_watermarks WHERE chat_id=-100')==91
        print('PASS: missing legacy titles schedule one safe source rescan after local recovery, respecting active jobs and subscriptions')
    finally:
        await conn.execute('SET search_path TO public')
        await conn.execute('DROP SCHEMA "'+schema+'" CASCADE')
        await conn.close()


asyncio.run(main())
