import asyncio
import os
import re
import uuid

import asyncpg
import bot_media_api
import bot_resource_mirror as mirror


class Acquire:
    def __init__(self,conn):self.conn=conn
    async def __aenter__(self):return self.conn
    async def __aexit__(self,*args):pass


class Pool:
    def __init__(self,conn):self.conn=conn
    def acquire(self):return Acquire(self.conn)


async def main():
    os.environ['TGARR_BOT_RESOURCE_MIRROR_ENABLED']='true'
    conn=await asyncpg.connect(os.environ['DB_DSN'])
    schema='mirror_search_'+uuid.uuid4().hex
    await conn.execute('CREATE SCHEMA "'+schema+'"')
    try:
        await conn.execute('SET search_path TO "'+schema+'"')
        await conn.execute('''CREATE TABLE bot_index_bots(bot_id bigint PRIMARY KEY,username text,title text,verified boolean,health text,health_generation bigint,audience text);
          CREATE TABLE bot_index_subscriptions(account_id bigint,bot_id bigint,PRIMARY KEY(account_id,bot_id));
          CREATE TABLE bot_account_dialogs(account_id bigint,bot_id bigint,PRIMARY KEY(account_id,bot_id));
          CREATE TABLE bot_index_public_sources(bot_id bigint,chat_id bigint,sender_id bigint,source_generation bigint);
          CREATE TABLE bot_index_resources(bot_id bigint,start_payload text,title text,health text);
          CREATE TABLE bot_index_origins(bot_id bigint,start_payload text,chat_id bigint,sender_id bigint);
          CREATE TABLE bot_index_bot_aliases(alias text,bot_id bigint);
          CREATE TABLE bot_direct_candidates(account_id bigint,bot_id bigint,start_payload text,title text);
          CREATE TABLE bot_direct_permissions(account_id bigint,bot_id bigint,enabled boolean,adapter text);
          CREATE TABLE bot_media_requests(id bigserial PRIMARY KEY,account_id bigint,bot_id bigint,start_payload text,
            source_title text,source_audience text,direct_origin boolean DEFAULT false,mirror_origin boolean DEFAULT false,
            auto_index boolean DEFAULT false,state text DEFAULT 'pending',file_unique_id text,updated_at timestamptz DEFAULT now(),
            media_verified_at timestamptz,verified_bot_generation bigint,UNIQUE(account_id,bot_id,start_payload));
          INSERT INTO bot_index_bots VALUES(7,'testbot','Test bot',true,'live',1,'sfw');
          INSERT INTO bot_index_subscriptions VALUES(1,7); INSERT INTO bot_account_dialogs VALUES(1,7);
          INSERT INTO bot_index_public_sources VALUES(7,-100,8,1)''')
        await mirror.ensure_schema(conn)
        def item(version,loc):
            return {'version':version,'kind':'location','state':'live','resource_id':10,'location_id':loc,
              'start_payload':'shared','title':'Example Show S01E01','chat_id':-100,'sender_id':8,'message_id':loc,
              'chat_username':'publicgroup','sender_username':'senderbot','bot_generation':1,'source_generation':1,
              'verification_basis':'public_consensus'}
        assert await mirror.apply_page(conn,1,7,0,{'items':[item(1,11),item(2,12)],'next':2})
        pool=Pool(conn);never=re.compile('a^')
        async def search(enabled):
            return await bot_media_api._search_local(pool,1,'Example Show',0,'sfw',never,never,enabled)
        rows,_,_=await search(False)
        assert not rows
        rows,_,_=await search(True)
        assert len(rows)==1 and rows[0]['mirror_origin'] and rows[0]['start']=='shared'
        request=await bot_media_api.enqueue_search_hit(conn,1,rows[0])
        assert request and await conn.fetchval('SELECT mirror_origin FROM bot_media_requests WHERE id=$1',request), (request,rows[0])
        await conn.execute("UPDATE bot_mirror_source SET state='unavailable' WHERE account_id=1 AND bot_id=7")
        assert not await bot_media_api.enqueue_search_hit(conn,1,rows[0])
        await conn.execute("UPDATE bot_mirror_source SET state='live' WHERE account_id=1 AND bot_id=7")
        await conn.execute("INSERT INTO bot_index_resources VALUES(7,'shared','Example Show S01E01','unknown'); INSERT INTO bot_index_origins VALUES(7,'shared',-100,8)")
        rows,_,_=await search(True)
        assert len(rows)==1 and not rows[0]['mirror_origin']  # local observation wins, no duplicate
        await conn.execute("UPDATE bot_index_resources SET health='dead'")
        rows,_,_=await search(True)
        assert not rows
        await conn.execute("UPDATE bot_index_resources SET health='unknown'; DELETE FROM bot_index_origins")
        await conn.execute('DELETE FROM bot_index_subscriptions WHERE account_id=1 AND bot_id=7')
        rows,_,_=await search(True)
        assert not rows
        print('PASS: local-only search gates mirrored results by subscription, generation, known-dead state and deduplicates local evidence')
    finally:
        await conn.execute('SET search_path TO public')
        await conn.execute('DROP SCHEMA "'+schema+'" CASCADE')
        await conn.close()


asyncio.run(main())
