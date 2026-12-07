"""Stage local bot search hits for on-demand Arr resolution.

This module performs no Telegram or center requests. A link is offered only when its title
names exactly the series or film that was asked for (bot_link_title); its size stays unknown
until Sonarr or Radarr grabs it, which is the first time anything is asked of the bot.
"""
import re
import uuid
import bot_media_api
import bot_direct_local
import bot_link_title

def tv_metadata(title):
    parsed=bot_link_title.parse(title)
    return (parsed['season'],parsed['episode']) if parsed else None


async def _found(pool,account,query,audience,adult_regex,blocked_regex):
    items=[];cursor=0
    for _ in range(4):
        page,next_cursor=await bot_media_api.search(pool,None,account,query,cursor,audience,adult_regex,blocked_regex)
        items.extend(page)
        if next_cursor==cursor:break
        cursor=next_cursor
    return items


async def _stage(pool,account,chosen):
    """Keep the chosen links as offers. A skipped row asks nothing of the bot until it is grabbed."""
    created=0
    async with pool.acquire() as conn:
        for item,kind in chosen:
            row=await conn.fetchval(f'''INSERT INTO bot_media_requests(account_id,bot_id,start_payload,source_title,
                    source_audience,direct_origin,mirror_origin,state,release_guid,release_category,release_season,release_episode,release_year)
                SELECT $1,$2,$3,$4,$5,$6,$7,'skipped',$8,$9,$10,$11,$12
                WHERE EXISTS(SELECT 1 FROM bot_index_bots b JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id
                    WHERE b.bot_id=$2 AND b.verified AND b.health='live' AND sub.account_id=$1)
                  AND (($6 AND EXISTS(SELECT 1 FROM bot_direct_candidates d JOIN bot_direct_permissions p
                    ON p.account_id=d.account_id AND p.bot_id=d.bot_id AND p.enabled AND p.adapter='sotv-v1'
                    WHERE d.account_id=$1 AND d.bot_id=$2 AND d.start_payload=$3 AND d.title=$4))
                    OR ($7::boolean AND EXISTS(SELECT 1 FROM (SELECT $1::bigint AS account_id,$2::bigint AS bot_id,
                      $3::text AS start_payload,$4::text AS source_title,true AS mirror_origin,false AS direct_origin) r
                      WHERE {bot_direct_local.mirror_candidate_sql('r')}))
                    OR (NOT $6 AND NOT $7 AND EXISTS(SELECT 1 FROM bot_index_resources x JOIN bot_index_origins o
                      ON o.bot_id=x.bot_id AND o.start_payload=x.start_payload JOIN bot_index_public_sources s
                      ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id
                      WHERE x.bot_id=$2 AND x.start_payload=$3 AND x.title=$4 AND x.health<>'dead')))
                  AND NOT EXISTS(SELECT 1 FROM bot_index_resources dead
                    WHERE dead.bot_id=$2 AND dead.start_payload=$3 AND dead.health='dead')
                -- a file fetched by an earlier version may have no season or episode recorded: what the
                -- title says fills such a gap, and nothing that is recorded is changed
                ON CONFLICT(account_id,bot_id,start_payload) DO UPDATE SET
                  release_guid=COALESCE(bot_media_requests.release_guid,EXCLUDED.release_guid),
                  release_category=CASE WHEN bot_media_requests.file_unique_id IS NULL THEN EXCLUDED.release_category ELSE COALESCE(bot_media_requests.release_category,EXCLUDED.release_category) END,
                  release_season=CASE WHEN bot_media_requests.file_unique_id IS NULL THEN EXCLUDED.release_season ELSE COALESCE(bot_media_requests.release_season,EXCLUDED.release_season) END,
                  release_episode=CASE WHEN bot_media_requests.file_unique_id IS NULL THEN EXCLUDED.release_episode ELSE COALESCE(bot_media_requests.release_episode,EXCLUDED.release_episode) END,
                  release_year=CASE WHEN bot_media_requests.file_unique_id IS NULL THEN EXCLUDED.release_year ELSE COALESCE(bot_media_requests.release_year,EXCLUDED.release_year) END
                WHERE bot_media_requests.source_title=EXCLUDED.source_title
                  AND bot_media_requests.direct_origin=EXCLUDED.direct_origin
                  AND bot_media_requests.mirror_origin=EXCLUDED.mirror_origin
                RETURNING id''',account,item['bot_id'],item['start'],item['title'],item['audience'],item['direct_origin'],
                item.get('mirror_origin',False),str(uuid.uuid4()),*kind)
            created+=bool(row)
    return created


async def stage_tv(pool,account,query,season,episode,audience,adult_regex,blocked_regex,anime=None):
    """Offer the links named as episodes of exactly this series. Nothing is asked of the bot."""
    wanted=bot_link_title.key(bot_link_title.without_year(query))
    if len(wanted)<2: return 0
    if episode is not None and len(query)+len(str(episode))+1<=100:
        query=query+' '+str(episode)
    chosen=[]
    for item in await _found(pool,account,query,audience,adult_regex,blocked_regex):
        parsed=bot_link_title.parse(item['title'])
        if (not parsed or bot_link_title.key(parsed['series'])!=wanted or (season is not None and parsed['season']!=season)
                or (episode is not None and parsed['episode']!=episode)): continue
        # asked for as an anime series or as any other: the bot's own mark decides which work this is
        if (anime is False and '动漫' in item['title']) or (anime is True and re.search('电视剧|国产剧',item['title'])): continue
        chosen.append((item,('tv',parsed['season'],parsed['episode'],None)))
    return await _stage(pool,account,chosen)


async def stage_movie(pool,account,query,audience,adult_regex,blocked_regex):
    """Offer the links named as one whole work with exactly this name. Nothing is asked of the bot."""
    name=bot_link_title.without_year(query); wanted=bot_link_title.key(name)
    if len(wanted)<2: return 0
    found=re.search(r'((?:19|20)\d{2})\)?\s*$',query)
    year=int(found.group(1)) if found and name!=query.strip() else None
    chosen=[(item,('movie',None,None,year)) for item in await _found(pool,account,name,audience,adult_regex,blocked_regex)
            if bot_link_title.key(bot_link_title.film(item['title']) or '')==wanted]
    return await _stage(pool,account,chosen)

async def lookup(pool,account,guid,audience,adult_regex,blocked_regex):
    """Find an unresolved candidate without resolving its Telegram link."""
    if type(account) is not int or account<=0 or not isinstance(guid,str): return None
    async with pool.acquire() as conn:
        row=await conn.fetchrow(f'''SELECT r.id,r.release_guid AS guid,r.source_title AS name,r.file_name,
            r.file_size AS size_bytes,r.release_category AS category,r.release_season AS season,
            r.release_episode AS episode,r.release_year AS movie_year,r.release_quality AS quality,
            r.mime_type,r.created_at AS posted_at,r.download_state,r.local_path,b.username,b.title AS bot_title,
            true AS candidate,b.audience AS bot_audience,r.source_audience
          FROM bot_media_requests r JOIN bot_index_bots b ON b.bot_id=r.bot_id AND b.verified AND b.health='live'
          JOIN bot_index_subscriptions sub ON sub.bot_id=r.bot_id AND sub.account_id=r.account_id
          WHERE r.account_id=$1 AND r.release_guid=$2 AND r.state IN ('skipped','pending','running')
            AND r.file_unique_id IS NULL AND ((r.release_category='tv' AND r.release_season>0 AND r.release_episode>0)
              OR r.release_category='movie')
            AND ({bot_direct_local.public_candidate_sql('r')} OR {bot_direct_local.candidate_sql('r',False)})
            AND (r.direct_origin OR r.mirror_origin OR EXISTS(SELECT 1 FROM bot_index_resources x WHERE x.bot_id=r.bot_id
              AND x.start_payload=r.start_payload AND x.title=r.source_title AND x.health<>'dead'))''',account,guid)
    if not row:return None
    text=' '.join(value or '' for value in (row['name'],row['file_name'],row['username'],row['bot_title']))
    adult=row['bot_audience']=='nsfw' or row['source_audience']=='nsfw' or bool(adult_regex.search(text))
    if blocked_regex.search(text) or (audience=='sfw' and adult) or (audience=='nsfw' and not adult):return None
    return row
