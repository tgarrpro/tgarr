import asyncio
import os
import uuid

import asyncpg
import bot_resource_mirror as mirror


def live(version, location, bot_generation=1, source_generation=1):
    return {'version':version,'kind':'location','state':'live','resource_id':100+location,'location_id':location,
      'start_payload':'p'+str(location),'title':'Example S01E01','chat_id':-100,'sender_id':88,'message_id':9,
      'chat_username':'publicgroup','sender_username':'senderbot','bot_generation':bot_generation,
      'source_generation':source_generation,'verification_basis':'public_consensus'}


async def main():
    conn=await asyncpg.connect(os.environ['DB_DSN'])
    schema='mirror_test_'+uuid.uuid4().hex
    await conn.execute('CREATE SCHEMA "'+schema+'"')
    try:
        await conn.execute('SET search_path TO "'+schema+'"')
        await conn.execute('''CREATE TABLE bot_index_subscriptions(account_id bigint,bot_id bigint,PRIMARY KEY(account_id,bot_id));
          CREATE TABLE bot_account_dialogs(account_id bigint,bot_id bigint,PRIMARY KEY(account_id,bot_id));
          CREATE TABLE bot_index_bots(bot_id bigint PRIMARY KEY,verified boolean,health text,health_generation bigint);
          CREATE TABLE bot_index_public_sources(bot_id bigint,chat_id bigint,sender_id bigint,source_generation bigint);
          CREATE TABLE bot_index_resources(bot_id bigint,start_payload text,health text);
          INSERT INTO bot_index_subscriptions VALUES(1,7),(1,8);
          INSERT INTO bot_account_dialogs VALUES(1,7),(1,8);
          INSERT INTO bot_index_bots VALUES(7,true,'live',1),(8,true,'live',1);
          INSERT INTO bot_index_public_sources VALUES(7,-100,88,1),(8,-100,88,1)''')
        await mirror.ensure_schema(conn)
        assert await mirror.apply_page(conn,1,7,0,{'items':[live(1,11)],'next':1})
        assert await mirror.apply_page(conn,1,8,0,{'items':[live(1,12)],'next':1})
        assert len(await mirror.eligible_locations(conn,1,7))==1
        assert len(await mirror.eligible_locations(conn,1,8))==1
        async def candidate(bot,payload,title,generation):
            return await conn.fetchval('''SELECT '''+mirror.candidate_sql('r',True)+''' FROM
              (SELECT 1::bigint AS account_id,$1::bigint AS bot_id,$2::text AS start_payload,$3::text AS source_title,
                $4::bigint AS verified_bot_generation,true AS mirror_origin,false AS direct_origin) r''',bot,payload,title,generation)
        assert await candidate(7,'p11','Example S01E01',1)
        assert not await candidate(7,'p11','Wrong title',1)

        assert await mirror.apply_page(conn,1,7,1,{'items':[{'version':2,'kind':'bot','state':'unavailable'}],'next':2})
        assert not await mirror.eligible_locations(conn,1,7)
        assert not await candidate(7,'p11','Example S01E01',1)
        assert len(await mirror.eligible_locations(conn,1,8))==1
        assert await conn.fetchval("SELECT state FROM bot_mirror_location WHERE bot_id=7 AND location_id=11")=='live'
        assert await mirror.apply_page(conn,1,7,2,{'items':[{'version':3,'kind':'bot','state':'live','health_generation':2}],'next':3})
        assert not await mirror.eligible_locations(conn,1,7)  # old generation does not reactivate
        await conn.execute('UPDATE bot_index_bots SET health_generation=2 WHERE bot_id=7')
        assert await mirror.apply_page(conn,1,7,3,{'items':[live(4,13,2)],'next':4})
        assert [r['location_id'] for r in await mirror.eligible_locations(conn,1,7)]==[13]
        await conn.execute('UPDATE bot_index_bots SET health_generation=1 WHERE bot_id=7')
        assert not await mirror.eligible_locations(conn,1,7)
        await conn.execute('UPDATE bot_index_bots SET health_generation=2 WHERE bot_id=7')
        scope={'version':5,'kind':'source','state':'unavailable','chat_id':-100,'sender_id':88}
        assert await mirror.apply_page(conn,1,7,4,{'items':[scope],'next':5})
        assert not await mirror.eligible_locations(conn,1,7)
        scope.update(version=6,state='live',generation=2,chat_username='publicgroup',sender_username='senderbot')
        assert await mirror.apply_page(conn,1,7,5,{'items':[scope],'next':6})
        assert not await mirror.eligible_locations(conn,1,7)  # source generation changed
        await conn.execute('UPDATE bot_index_public_sources SET source_generation=2 WHERE bot_id=7')
        assert await mirror.apply_page(conn,1,7,6,{'items':[live(7,14,2,2)],'next':7})
        assert [r['location_id'] for r in await mirror.eligible_locations(conn,1,7)]==[14]
        await conn.execute("INSERT INTO bot_index_resources VALUES(7,'p14','dead')")
        assert not await mirror.eligible_locations(conn,1,7)
        await conn.execute("DELETE FROM bot_index_resources WHERE bot_id=7 AND start_payload='p14'")
        gone={'version':8,'kind':'location','state':'dead','resource_id':114,'location_id':14}
        assert await mirror.apply_page(conn,1,7,7,{'items':[gone],'next':8})
        assert not await mirror.eligible_locations(conn,1,7)
        wrong=live(9,14,2,2)
        wrong['resource_id']=999
        try:
            await mirror.apply_page(conn,1,7,8,{'items':[wrong],'next':9})
            raise AssertionError('changed location identity accepted')
        except ValueError:
            pass
        assert await conn.fetchval('SELECT version FROM bot_mirror_cursor WHERE account_id=1 AND bot_id=7')==8
        assert await conn.fetchval('SELECT state FROM bot_mirror_location WHERE account_id=1 AND bot_id=7 AND location_id=14')=='dead'
        try:
            await mirror.apply_page(conn,1,7,7,{'items':[],'next':8})
            raise AssertionError('stale page accepted')
        except ValueError:
            pass
        await conn.execute('DELETE FROM bot_index_subscriptions WHERE account_id=1 AND bot_id=8')
        assert not await mirror.eligible_locations(conn,1,8)
        assert not await mirror.apply_page(conn,1,8,1,{'items':[live(2,15)],'next':2})
        assert await conn.fetchval('SELECT version FROM bot_mirror_cursor WHERE account_id=1 AND bot_id=8')==1
        token=uuid.uuid4()
        assert await mirror.begin_snapshot(conn,1,7,token,20)
        assert not await mirror.eligible_locations(conn,1,7)  # stale mirror remains hidden during rebuild
        item=live(1,20,2,2)
        for key in ('version','kind','state'):item.pop(key)
        page={'anchor':20,'items':[item],'next':20,'done':False}
        assert await mirror.stage_snapshot_page(conn,1,7,token,0,page,1)
        try:
            await mirror.stage_snapshot_page(conn,1,7,token,0,page,1)
            raise AssertionError('replayed snapshot page accepted')
        except ValueError:pass
        assert await mirror.stage_snapshot_page(conn,1,7,token,20,{'anchor':20,'items':[],'next':20,'done':True},1)
        events=[{'version':21,'kind':'source','state':'unavailable','chat_id':-100,'sender_id':88},
                {'version':22,'kind':'bot','state':'unavailable'}]
        assert await mirror.stage_replay_page(conn,1,7,token,20,{'items':events,'next':22})
        assert await conn.fetchval('SELECT count(*) FROM bot_mirror_snapshot_location WHERE token=$1',token)==1
        assert await conn.fetchval('SELECT state FROM bot_mirror_snapshot_source WHERE token=$1',token)=='unavailable'
        assert await conn.fetchval('SELECT state FROM bot_mirror_snapshot_bot WHERE token=$1',token)=='unavailable'
        assert not await mirror.eligible_locations(conn,1,7)
        await conn.execute('DELETE FROM bot_index_subscriptions WHERE account_id=1 AND bot_id=7')
        assert not await mirror.stage_replay_page(conn,1,7,token,22,{'items':[],'next':22})
        assert await conn.fetchval('SELECT replay_cursor FROM bot_mirror_snapshot WHERE token=$1',token)==22
        await conn.execute('INSERT INTO bot_index_subscriptions VALUES(1,7)')
        try:
            await mirror.activate_snapshot(conn,1,7,token,22,False)
            raise AssertionError('unconfirmed snapshot activated')
        except ValueError:pass
        assert not await mirror.eligible_locations(conn,1,7)
        assert await mirror.activate_snapshot(conn,1,7,token,22,True)
        assert not await mirror.eligible_locations(conn,1,7)  # replayed scope invalidations took effect
        assert await conn.fetchval('SELECT valid FROM bot_mirror_cursor WHERE account_id=1 AND bot_id=7')
        assert await conn.fetchval('SELECT state FROM bot_mirror_bot WHERE account_id=1 AND bot_id=7')=='unavailable'
        assert not await conn.fetchval('SELECT 1 FROM bot_mirror_snapshot WHERE token=$1',token)
        assert await conn.fetchval('SELECT 1 FROM bot_mirror_finish_outbox WHERE token=$1',token)
        # A busy bot may change more than 10,000 times during a slow restore.
        # Replay updates one staged scope rather than storing every event.
        await conn.execute('INSERT INTO bot_index_subscriptions VALUES(1,8)')
        busy_token=uuid.uuid4()
        assert await mirror.begin_snapshot(conn,1,8,busy_token,100)
        assert await mirror.stage_snapshot_page(conn,1,8,busy_token,0,{'anchor':100,'items':[],'next':0,'done':True},20)
        cursor=100
        for _ in range(501):
            events=[{'version':cursor+n,'kind':'bot','state':'live','health_generation':1} for n in range(1,21)]
            assert await mirror.stage_replay_page(conn,1,8,busy_token,cursor,{'items':events,'next':cursor+20})
            cursor+=20
        assert await mirror.stage_replay_page(conn,1,8,busy_token,cursor,{'items':[],'next':cursor})
        assert await conn.fetchval('SELECT count(*) FROM bot_mirror_snapshot_bot WHERE token=$1',busy_token)==1
        locker=await asyncpg.connect(os.environ['DB_DSN'])
        unsub=await asyncpg.connect(os.environ['DB_DSN'])
        try:
            await locker.execute('SET search_path TO "'+schema+'"')
            await unsub.execute('SET search_path TO "'+schema+'"')
            transaction=locker.transaction();await transaction.start()
            await locker.execute('LOCK TABLE bot_mirror_location IN ACCESS EXCLUSIVE MODE')
            activation=asyncio.create_task(mirror.activate_snapshot(conn,1,8,busy_token,cursor,True))
            await asyncio.sleep(.2)
            assert not activation.done()
            await asyncio.wait_for(unsub.execute('DELETE FROM bot_index_subscriptions WHERE account_id=1 AND bot_id=8'),timeout=2)
            await transaction.commit()
            assert await asyncio.wait_for(activation,timeout=5)
            assert not await mirror.eligible_locations(conn,1,8)
        finally:
            await locker.close();await unsub.close()
        print('PASS: subscribed mirrors preserve evidence, isolate bots, enforce generations and hide immediately on unsubscribe')
    finally:
        await conn.execute('SET search_path TO public')
        await conn.execute('DROP SCHEMA "'+schema+'" CASCADE')
        await conn.close()


asyncio.run(main())
