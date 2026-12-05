"""Account-local verified bot videos for existing catalog and *arr surfaces."""
import re
import bot_direct_local

async def list_verified(pool,account,q='',category=None,season=None,episode=None,
                        audience='sfw',adult_regex='a^',blocked_regex='a^',
                        min_bytes=0,local=False,limit=100,offset=0,guid=None):
    if type(account) is not int or not 0<account<2**63: return []
    if category not in (None,'movie','tv'): return []
    if audience not in ('sfw','nsfw','any'): audience='sfw'
    if type(limit) is not int or type(offset) is not int: raise ValueError('invalid pagination')
    words=(q or '').lower().split()[:10]
    async with pool.acquire() as conn:
        rows=await conn.fetch(f'''SELECT r.id,r.release_guid AS guid,r.source_title AS name,r.file_name,
               r.file_size AS size_bytes,r.release_category AS category,r.release_season AS season,
               r.release_episode AS episode,r.release_year AS movie_year,r.release_quality AS quality,
               r.mime_type,r.media_verified_at AS posted_at,r.download_state,r.local_path,b.username,b.title AS bot_title
            FROM bot_media_requests r
            JOIN bot_index_bots b ON b.bot_id=r.bot_id AND b.verified AND b.health='live'
              AND b.health_generation=r.verified_bot_generation
            JOIN bot_index_subscriptions sub ON sub.bot_id=r.bot_id AND sub.account_id=r.account_id
            WHERE r.account_id=$1 AND r.state='ready' AND r.release_guid IS NOT NULL AND r.file_unique_id IS NOT NULL
              AND r.media_verified_at>now()-interval '45 days'
              AND (EXISTS(SELECT 1 FROM bot_index_resources x JOIN bot_index_origins o
                ON o.bot_id=x.bot_id AND o.start_payload=x.start_payload
                JOIN bot_index_public_sources s ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id
                WHERE x.bot_id=r.bot_id AND x.start_payload=r.start_payload AND x.health<>'dead'
                  AND o.chat_id=r.verified_chat_id AND o.sender_id=r.verified_sender_id
                  AND o.message_id=r.verified_message_id AND s.source_generation=r.verified_source_generation)
                   OR {bot_direct_local.eligible_sql('r')})
              AND ($3::text IS NULL OR r.release_category=$3)
              AND ($13::text IS NULL OR r.release_guid=$13)
              AND ($4::integer IS NULL OR r.release_season=$4)
              AND ($5::integer IS NULL OR r.release_episode=$5)
              AND COALESCE(r.file_size,0)>=$9 AND (NOT $10::boolean OR r.download_state='ready')
              AND $8::boolean
              AND ($6='any' OR ($6='nsfw' AND (b.audience='nsfw' OR r.source_audience='nsfw'
                    OR r.source_title ~* $7 OR COALESCE(r.file_name,'') ~* $7 OR b.username ~* $7 OR b.title ~* $7))
                OR ($6='sfw' AND NOT (b.audience='nsfw' OR r.source_audience='nsfw'
                    OR r.source_title ~* $7 OR COALESCE(r.file_name,'') ~* $7 OR b.username ~* $7 OR b.title ~* $7)))
              AND NOT EXISTS(SELECT 1 FROM unnest($2::text[]) w WHERE position(w IN
                  lower(r.source_title || ' ' || COALESCE(r.file_name,'')))=0)
            ORDER BY r.media_verified_at DESC,r.id DESC LIMIT $11 OFFSET $12''',
            account,words,category,season,episode,audience,adult_regex,True,max(0,min_bytes),local,
            max(1,min(limit,200)),max(0,offset),guid)
    blocked=re.compile(blocked_regex,re.I) if isinstance(blocked_regex,str) else blocked_regex
    return [r for r in rows if not blocked.search(' '.join(x or '' for x in (r['name'],r['file_name'],r['username'],r['bot_title'])))]
