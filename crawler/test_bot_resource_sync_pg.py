import asyncio
import os
import uuid

import asyncpg
import bot_resource_mirror as mirror
import bot_resource_sync as sync
import bot_resource_transport as transport


class Acquire:
    def __init__(self,conn):self.conn=conn
    async def __aenter__(self):return self.conn
    async def __aexit__(self,*args):pass


class Pool:
    def __init__(self,conn):self.conn=conn
    def acquire(self):return Acquire(self.conn)


class Network:
    def __init__(self):self.supported=False;self.calls=[]
    async def capabilities(self):
        self.calls.append(('capability',))
        if not self.supported:raise transport.Unsupported()
        return True
    async def delta(self,cursors):
        self.calls.append(('delta',tuple(bot for bot,_ in cursors)))
        return [{'bot_id':bot,'items':[],'next':after} for bot,after in cursors],False
    async def finish_snapshot(self,token):
        self.calls.append(('finish',token));return True


async def main():
    conn=await asyncpg.connect(os.environ['DB_DSN'])
    schema='sync_test_'+uuid.uuid4().hex
    await conn.execute('CREATE SCHEMA "'+schema+'"')
    try:
        await conn.execute('SET search_path TO "'+schema+'"')
        await conn.execute('''CREATE TABLE config(key text PRIMARY KEY,value text,updated_at timestamptz DEFAULT now());
          CREATE TABLE bot_index_subscriptions(account_id bigint,bot_id bigint,PRIMARY KEY(account_id,bot_id));
          CREATE TABLE bot_account_dialogs(account_id bigint,bot_id bigint,PRIMARY KEY(account_id,bot_id));
          CREATE TABLE bot_index_bots(bot_id bigint PRIMARY KEY,verified boolean,health text);
          CREATE TABLE bot_index_resources(bot_id bigint,start_payload text,health text);
          CREATE TABLE downloads(status text);CREATE TABLE bot_media_requests(state text,download_state text);
          CREATE TABLE bot_direct_search_jobs(state text);CREATE TABLE bot_direct_harvest_jobs(state text)''')
        await mirror.ensure_schema(conn)
        pool=Pool(conn);network=Network()
        assert not await sync.has_work(conn,1)
        assert await sync.step(pool,network,1,False)==(False,False)
        assert not network.calls
        await conn.execute('''INSERT INTO bot_index_bots SELECT n,true,'live' FROM generate_series(7,18) n;
          INSERT INTO bot_index_subscriptions SELECT 1,n FROM generate_series(7,18) n;
          INSERT INTO bot_account_dialogs SELECT 1,n FROM generate_series(7,18) n''')
        assert await sync.has_work(conn,1)
        results=await asyncio.gather(sync.capability(pool,network),sync.capability(pool,network))
        assert results==[(False,True),(False,False)]
        assert network.calls==[('capability',)]
        await conn.execute("UPDATE config SET value='0' WHERE key='bot_mirror_capability_until'")
        network.supported=True
        assert await sync.capability(pool,network)==(True,True)
        assert await sync.capability(pool,network)==(True,False)
        assert await sync.step(pool,network,1,False)==(False,True)
        assert network.calls[-1]==('delta',tuple(range(7,17)))
        assert await sync.step(pool,network,1,False)==(False,True)
        assert network.calls[-1]==('delta',(17,18))

        token=uuid.uuid4()
        assert await mirror.begin_snapshot(conn,1,7,token,0)
        await conn.execute('DELETE FROM bot_index_subscriptions WHERE account_id=1 AND bot_id=7')
        assert await sync.step(pool,network,1,True)==(True,False)
        assert await conn.fetchval('SELECT 1 FROM bot_mirror_finish_outbox WHERE token=$1',token)
        assert await sync.step(pool,network,1,True)==(True,True)
        assert network.calls[-1]==('finish',token)
        assert not await conn.fetchval('SELECT 1 FROM bot_mirror_finish_outbox WHERE token=$1',token)
        assert not await sync._busy(conn)
        await conn.execute("INSERT INTO bot_direct_search_jobs VALUES('running')")
        assert await sync._busy(conn)
        await conn.execute("DELETE FROM bot_direct_search_jobs; CREATE TABLE debrid_jobs(state text); INSERT INTO debrid_jobs VALUES('downloading')")
        assert await sync._busy(conn)
        print('PASS: cached capability, fair bounded empty polls, orphan cleanup and foreground priority')
    finally:
        await conn.execute('SET search_path TO public')
        await conn.execute('DROP SCHEMA "'+schema+'" CASCADE')
        await conn.close()


asyncio.run(main())
