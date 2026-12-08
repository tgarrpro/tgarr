import asyncio
import os
from starlette.requests import Request
import main


async def probe():
    async def no_background(): pass
    for name in ('_metadata_worker','_audio_metadata_worker','_stats_snapshot_worker','_ebook_queue_restore',
                 '_arr_alias_sync_worker','_usenet_scan_worker','_usenet_index_worker','_private_keep_worker',
                 '_export_worker','_cache_gc_worker','_tts_housekeeping','_vision_worker','_usenet_grab_worker',
                 '_archive_grab_worker','_course_report_worker','_course_catalogue_worker','_archive_arr_worker',
                 '_update_check_worker','_packs_heal'):
        setattr(main,name,no_background)
    await main._startup()
    main._me_id=lambda:12
    main._signed_in=lambda:True
    main.login.session_exists=lambda:True
    main._is_revoked=lambda:False
    async def dc(): return 1
    async def noop(): pass
    main._get_my_dc=dc
    main._refresh_series_aliases=noop
    guid='11111111-2222-4333-8444-555555555555'
    async with main.db_pool.acquire() as c:
        channel=await c.fetchval("INSERT INTO channels(tg_chat_id,username,title,audience) VALUES(-100555,'samplechannel','Channel','sfw') RETURNING id")
        message=await c.fetchval("""INSERT INTO messages(channel_id,tg_message_id,tg_chat_id,file_name,file_size,
            media_type,posted_at,file_dc) VALUES($1,10,-100555,'Bot.Show.S01E02.channel.mp4',16,'video',now()-interval '1 day',1) RETURNING id""",channel)
        channel_guid=await c.fetchval("""INSERT INTO releases(name,category,season,episode,quality,size_bytes,posted_at,
            primary_msg_id,parse_score) VALUES('Bot.Show.S01E02.channel','tv',1,2,'1080p',16,now()-interval '1 day',$1,0.8)
            RETURNING guid::text""",message)
        await c.execute("INSERT INTO bot_index_bots(bot_id,username,title,verified,health) VALUES(42,'samplebot','Sample',true,'live')")
        await c.execute("INSERT INTO bot_index_subscriptions(account_id,bot_id) VALUES(12,42)")
        await c.execute("INSERT INTO bot_account_dialogs(account_id,bot_id,username,title) VALUES(12,42,'samplebot','Sample')")
        await c.execute("INSERT INTO bot_index_public_sources(bot_id,chat_id,chat_username,sender_id,sender_username) VALUES(42,-100123,'samplegroup',123,'senderbot')")
        await c.execute("INSERT INTO bot_index_resources(bot_id,start_payload,title) VALUES(42,'one','Bot.Show.S01E02.1080p')")
        await c.execute("INSERT INTO bot_index_origins(bot_id,start_payload,chat_id,sender_id,message_id,posted_at) VALUES(42,'one',-100123,123,55,now()-interval '1 day')")
        await c.execute("""INSERT INTO bot_media_requests(account_id,bot_id,start_payload,state,file_unique_id,file_size,
            file_name,source_title,release_guid,release_category,release_season,release_episode,release_quality,media_verified_at,
            verified_bot_generation,verified_source_generation,verified_chat_id,verified_sender_id,verified_message_id)
            VALUES(12,42,'one','ready','abcdefghijklmnop',16,'Bot.Show.S01E02.1080p.mp4',
              'Bot.Show.S01E02.1080p',$1,'tv',1,2,'1080p',now(),-1,-1,-100123,123,55)""",guid)
    videos=await main.page_videos(q='Bot.Show',min_mb=0,limit=120,offset=0,aud=None,local=0,fav=0,sort='new',src=None)
    channels=await main.page_channels(q='samplebot',show='all',sort='films',order='',offset=0,limit=50,
                                      min_members=None,eligible=0,audience='')
    assert b'@samplebot' in channels.body and b'Links' in channels.body and b'Fetched' in channels.body
    assert b'/bot-media/watch/' in videos.body
    assert ('/watch/'+str(message)).encode() in videos.body
    releases=await main.page_releases(q='Bot.Show',cat='tv',view='grid',limit=120,offset=0,min_mb=0,aud=None,work=None,sort='new')
    assert b'/bot-media/watch/' in releases.body
    assert ('/watch/'+str(message)).encode() in releases.body
    await main.page_releases(q='Bot.Show',cat='tv',view='grid',limit=120,offset=0,min_mb=0,aud=None,work='m:other',sort='new')
    scope={'type':'http','scheme':'http','server':('127.0.0.1',8088),'path':'/newznab/api',
           'root_path':'','query_string':b'','headers':[],'client':('127.0.0.1',1234),'method':'GET'}
    req=Request(scope)
    missing=await main.newznab_api(req,t='tvsearch',q='Unindexed Example',season=1,ep=1,imdbid=None,tmdbid=None,
                                  tvdbid=None,cat=None,limit=100,offset=0,apikey='tgarr',id=None)
    assert b'<item>' not in missing.body
    async with main.db_pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM bot_target_queries WHERE account_id=12 AND query='Unindexed Example' AND state='pending'")==1
    feed=await main.newznab_api(req,t='tvsearch',q='Bot.Show',season=1,ep=2,imdbid=None,tmdbid=None,
                               tvdbid=None,cat=None,limit=100,offset=0,apikey='tgarr',id=None)
    assert guid.encode() in feed.body
    assert channel_guid.encode() in feed.body
    first=await main.newznab_api(req,t='tvsearch',q='Bot.Show',season=None,ep=2,imdbid=None,tmdbid=None,
                                tvdbid=None,cat=None,limit=1,offset=0,apikey='tgarr',id=None)
    second=await main.newznab_api(req,t='tvsearch',q='Bot.Show',season=None,ep=2,imdbid=None,tmdbid=None,
                                 tvdbid=None,cat=None,limit=1,offset=1,apikey='tgarr',id=None)
    assert channel_guid.encode() in first.body and guid.encode() in second.body
    main._me_id=lambda:13
    other=await main.newznab_api(req,t='tvsearch',q='Bot.Show',season=None,ep=2,imdbid=None,tmdbid=None,
                                 tvdbid=None,cat=None,limit=100,offset=0,apikey='tgarr',id=None)
    assert guid.encode() not in other.body and channel_guid.encode() in other.body
    main._me_id=lambda:12
    async with main.db_pool.acquire() as c:
        await c.execute('UPDATE bot_index_public_sources SET source_generation=2 WHERE bot_id=42')
    invalid=await main.newznab_api(req,t='tvsearch',q='Bot.Show',season=None,ep=2,imdbid=None,tmdbid=None,
                                   tvdbid=None,cat=None,limit=100,offset=0,apikey='tgarr',id=None)
    assert guid.encode() not in invalid.body and channel_guid.encode() in invalid.body
    hidden_video=await main.page_videos(q='Bot.Show',min_mb=0,limit=120,offset=0,aud=None,local=0,fav=0,sort='new',src=None)
    hidden_release=await main.page_releases(q='Bot.Show',cat='tv',view='grid',limit=120,offset=0,min_mb=0,aud=None,work=None,sort='new')
    assert b'/bot-media/watch/' not in hidden_video.body and b'/bot-media/watch/' not in hidden_release.body
    assert (await main._handle_grab(guid)).status_code==404
    async with main.db_pool.acquire() as c:
        await c.execute('UPDATE bot_index_public_sources SET source_generation=-1 WHERE bot_id=42')
    stub=await main._handle_grab(guid)
    assert ('tgarr-'+guid).encode() in stub.body
    assert (await main.api_grab(guid))['status']=='queued'
    result=await main._sab_addurl(guid,None,'tv')
    assert result['status'] and result['nzo_ids']==['tgarr-'+guid]
    queue=await main._sab_queue()
    assert any(s['nzo_id']=='tgarr-'+guid for s in queue['queue']['slots'])
    main._me_id=lambda:13
    assert not any(s['nzo_id']=='tgarr-'+guid for s in (await main._sab_queue())['queue']['slots'])
    main._me_id=lambda:12
    await main._sab_delete('tgarr-'+guid)
    queue=await main._sab_queue()
    assert not any(s['nzo_id']=='tgarr-'+guid for s in queue['queue']['slots'])
    assert (await main._sab_addurl(guid,None,'tv'))['status']
    async with main.db_pool.acquire() as c:
        await c.execute("UPDATE bot_arr_jobs SET state='completed',output_path='/downloads/tgarr/test/film.mp4',finished_at=now() WHERE release_guid=$1",guid)
    history=await main._sab_history()
    assert any(s['nzo_id']=='tgarr-'+guid and s['status']=='Completed' and s['category']=='tv' for s in history['history']['slots'])
    await main._sab_history_delete('tgarr-'+guid)
    assert not any(s['nzo_id']=='tgarr-'+guid for s in (await main._sab_history())['history']['slots'])
    # A grab that failed and is grabbed again is a new download to Sonarr: it keeps "failed"
    # against the old id for as long as it runs and never imports what arrives under it.
    async with main.db_pool.acquire() as c:
        await c.execute("UPDATE bot_arr_jobs SET state='failed',output_path=NULL,hidden=false WHERE release_guid=$1",guid)
    assert any(s['nzo_id']=='tgarr-'+guid and s['status']=='Failed' for s in (await main._sab_history())['history']['slots'])
    again=await main._sab_addurl(guid,None,'tv')
    assert again['status'] and again['nzo_ids']==['tgarr-'+guid+'-r1'],again
    assert any(s['nzo_id']=='tgarr-'+guid+'-r1' for s in (await main._sab_queue())['queue']['slots'])
    await main._sab_history_delete('tgarr-'+guid)            # Sonarr clearing the failed one
    await main._sab_delete('tgarr-'+guid)
    assert any(s['nzo_id']=='tgarr-'+guid+'-r1' for s in (await main._sab_queue())['queue']['slots'])
    await main._sab_delete('tgarr-'+guid+'-r1')
    assert not any(s['nzo_id'].startswith('tgarr-'+guid) for s in (await main._sab_queue())['queue']['slots'])
    print('PASS: bot video, releases, Newznab, NZB, SAB queue and cancellation',flush=True)
    await main.db_pool.close()


asyncio.run(probe())
