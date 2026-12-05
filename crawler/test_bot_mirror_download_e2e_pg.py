import asyncio
import os
import re
import tempfile
import uuid
from types import SimpleNamespace as NS

import asyncpg
import bot_arr
import bot_candidate_catalog as candidate
import bot_index
import bot_media_api as api
import bot_media_download as downloader
import bot_media_jobs as jobs
import bot_release_catalog as catalog
import bot_resource_mirror as mirror


class Acquire:
    def __init__(self,conn):self.conn=conn
    async def __aenter__(self):return self.conn
    async def __aexit__(self,*args):pass


class Pool:
    def __init__(self,conn):self.conn=conn
    def acquire(self):return Acquire(self.conn)


def item(version,location,payload,title):
    return {'version':version,'kind':'location','state':'live','resource_id':100+location,'location_id':location,
      'start_payload':payload,'title':title,'chat_id':-100,'sender_id':8,'message_id':location,
      'chat_username':'publicgroup','sender_username':'senderbot','bot_generation':1,'source_generation':1,
      'verification_basis':'public_consensus'}


async def main():
    os.environ['TGARR_BOT_RESOURCE_MIRROR_ENABLED']='true'
    os.environ['TGARR_ARR_GID']=str(os.getgid())
    conn=await asyncpg.connect(os.environ['DB_DSN'])
    schema='mirror_download_'+uuid.uuid4().hex
    await conn.execute('CREATE SCHEMA "'+schema+'"')
    try:
        await conn.execute('SET search_path TO "'+schema+'"')
        await bot_index.ensure_schema(conn)
        await jobs.ensure_schema(conn)
        await api.ensure_schema(conn)
        await conn.execute('''CREATE TABLE series_aliases(alias_text text,canonical_title text,season integer,kind text);
          INSERT INTO bot_index_bots(bot_id,username,title,verified,health,health_generation,audience)
            VALUES(7,'testbot','Test bot',true,'live',1,'sfw');
          INSERT INTO bot_index_subscriptions(account_id,bot_id) VALUES(1,7);
          INSERT INTO bot_account_dialogs(account_id,bot_id,username,title) VALUES(1,7,'testbot','Test bot');
          INSERT INTO bot_index_bot_aliases(alias,bot_id) VALUES('testbot',7);
          INSERT INTO bot_index_public_sources(bot_id,chat_id,chat_username,sender_id,sender_username,source_generation)
            VALUES(7,-100,'publicgroup',8,'senderbot',1)''')
        entries=[item(1,11,'manual','Example.Show.S01E01.1080p'),item(2,12,'arr','Example.Show.S01E02.1080p')]
        assert await mirror.apply_page(conn,1,7,0,{'items':entries,'next':2})
        pool=Pool(conn);never=re.compile('a^')
        results,_=await api.search(pool,None,1,'Example.Show',0,'any',never,never)
        assert len(results)==2 and all(x['mirror_origin'] for x in results)
        manual=next(x for x in results if x['start']=='manual')
        request=await api.enqueue_search_hit(conn,1,manual)
        assert request and await conn.fetchval('SELECT mirror_origin FROM bot_media_requests WHERE id=$1',request)
        media1=NS(file_name='Example.Show.S01E01.1080p.mp4',file_size=3,mime_type='video/mp4',file_unique_id='abcdefghijklmnop')
        msg1=NS(id=81,video=media1,chat=NS(id=7),from_user=NS(id=7))
        calls=[]
        async def resolve1(*args,**kwargs):calls.append('manual');return msg1
        assert await jobs.run_once(pool,None,None,1,resolve=resolve1)
        assert calls==['manual']
        row=await conn.fetchrow('SELECT state,verified_bot_generation FROM bot_media_requests WHERE id=$1',request)
        assert row['state']=='ready' and row['verified_bot_generation']==1
        assert await conn.fetchval('SELECT count(*) FROM bot_verified_media_outbox')==0
        assert len(await catalog.list_verified(pool,1,q='Example.Show',audience='any'))==1

        assert await candidate.stage_tv(pool,1,'Example.Show',1,2,'any',never,never)==1
        arr=await conn.fetchrow("SELECT id,release_guid,mirror_origin,state FROM bot_media_requests WHERE start_payload='arr'")
        assert arr['mirror_origin'] and arr['state']=='skipped'
        assert await bot_arr.enqueue(conn,1,arr['id'],arr['release_guid'],'tv',allow_unresolved=True)
        media2=NS(file_name='Example.Show.S01E02.1080p.mp4',file_size=3,mime_type='video/mp4',file_unique_id='qrstuvwxyzabcdef')
        msg2=NS(id=82,video=media2,chat=NS(id=7),from_user=NS(id=7))
        async def resolve2(*args,**kwargs):calls.append('arr');return msg2
        assert await jobs.run_once(pool,None,None,1,resolve=resolve2)
        class Client:
            async def get_me(self):return NS(id=1)
            async def get_messages(self,bot,mid):return msg2
            async def download_media(self,msg,file_name):
                with open(file_name,'wb') as file:file.write(b'abc')
                return file_name
        async def limited(method,fn,**kwargs):return await fn()
        with tempfile.TemporaryDirectory(prefix='tgarr-mirror-test-') as root:
            assert await downloader.run_once(pool,Client(),limited,1,root=root,resolve=resolve2)
            completed=await conn.fetchrow('SELECT state,output_path FROM bot_arr_jobs WHERE request_id=$1',arr['id'])
            assert completed['state']=='completed' and open(completed['output_path'],'rb').read()==b'abc'
        assert await conn.fetchval('SELECT count(*) FROM bot_verified_media_outbox')==0
        assert await mirror.apply_page(conn,1,7,2,{'items':[
          item(3,13,'revoked','Example.Show.S01E03.1080p'),
          item(4,14,'interrupted','Example.Show.S01E04.1080p')],'next':4})
        assert await candidate.stage_tv(pool,1,'Example.Show',1,4,'any',never,never)==1
        interrupted=await conn.fetchrow("SELECT id,release_guid FROM bot_media_requests WHERE start_payload='interrupted'")
        assert await bot_arr.enqueue(conn,1,interrupted['id'],interrupted['release_guid'],'tv',allow_unresolved=True)
        media4=NS(file_name='Example.Show.S01E04.1080p.mp4',file_size=3,mime_type='video/mp4',file_unique_id='ghijklmnopqrstuv')
        msg4=NS(id=84,video=media4,chat=NS(id=7),from_user=NS(id=7))
        async def resolve4(*args,**kwargs):return msg4
        assert await jobs.run_once(pool,None,None,1,resolve=resolve4)
        class UnsubscribeDuringDownload(Client):
            async def get_messages(self,bot,mid):return msg4
            async def download_media(self,msg,file_name):
                with open(file_name,'wb') as file:file.write(b'abc')
                await conn.execute('DELETE FROM bot_index_subscriptions WHERE account_id=1 AND bot_id=7')
                return file_name
        with tempfile.TemporaryDirectory(prefix='tgarr-mirror-revoke-') as root:
            assert await downloader.run_once(pool,UnsubscribeDuringDownload(),limited,1,root=root,resolve=resolve4)
            failed=await conn.fetchrow('SELECT state,output_path FROM bot_arr_jobs WHERE request_id=$1',interrupted['id'])
            assert failed['state']=='failed' and failed['output_path'] is None
            assert not any(files for _,_,files in os.walk(root))
        assert not (await api.search(pool,None,1,'Example.Show',0,'any',never,never))[0]
        await conn.execute('INSERT INTO bot_index_subscriptions(account_id,bot_id) VALUES(1,7)')
        assert await candidate.stage_tv(pool,1,'Example.Show',1,3,'any',never,never)==1
        revoked=await conn.fetchrow("SELECT id,release_guid FROM bot_media_requests WHERE start_payload='revoked'")
        assert await bot_arr.enqueue(conn,1,revoked['id'],revoked['release_guid'],'tv',allow_unresolved=True)
        assert await mirror.apply_page(conn,1,7,4,{'items':[{'version':5,'kind':'source','state':'unavailable',
          'chat_id':-100,'sender_id':8}],'next':5})
        before=len(calls)
        assert not await jobs.run_once(pool,None,None,1,resolve=resolve1)
        assert len(calls)==before
        assert not await downloader.run_once(pool,Client(),limited,1,root=tempfile.gettempdir(),resolve=resolve1)
        assert await conn.fetchval('SELECT state FROM bot_arr_jobs WHERE request_id=$1',revoked['id'])=='failed'
        assert not await catalog.list_verified(pool,1,q='Example.Show',audience='any')
        assert not (await api.search(pool,None,1,'Example.Show',0,'any',never,never))[0]
        print('PASS: mirrored local search, on-demand bot resolution and Arr download respect subscription and source validity')
    finally:
        await conn.execute('SET search_path TO public')
        await conn.execute('DROP SCHEMA "'+schema+'" CASCADE')
        await conn.close()


asyncio.run(main())
