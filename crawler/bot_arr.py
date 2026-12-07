"""Durable download requests for verified local bot releases."""
import re
import os
import bot_direct_local

SCHEMA='''
CREATE TABLE IF NOT EXISTS bot_arr_jobs (
 request_id BIGINT PRIMARY KEY REFERENCES bot_media_requests(id) ON DELETE CASCADE,
 account_id BIGINT NOT NULL,release_guid TEXT NOT NULL UNIQUE,category TEXT,
 state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','downloading','completed','failed','cancelled')),
 output_path TEXT,bytes_done BIGINT NOT NULL DEFAULT 0,hidden BOOLEAN NOT NULL DEFAULT false,
 requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),finished_at TIMESTAMPTZ
);
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS download_persistent BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS verification_retry_after TIMESTAMPTZ;
ALTER TABLE bot_arr_jobs ADD COLUMN IF NOT EXISTS attempt INTEGER NOT NULL DEFAULT 0;
'''
_GUID=re.compile(r'^[0-9a-f-]{36}$')


async def ensure_schema(conn): await conn.execute(SCHEMA)


def download_id(guid,attempt=0):
    """The id Sonarr/Radarr know a grab by. A link grabbed again after it failed or was removed gets
    a new one: Sonarr keeps "failed" against an id for as long as it runs, and a file that then
    arrived under the same id was never imported (19 episodes waited until Sonarr was restarted)."""
    return f'tgarr-{guid}' if not attempt else f'tgarr-{guid}-r{int(attempt)}'


_DOWNLOAD_ID=re.compile(r'^tgarr-([0-9a-fA-F-]{36})(?:-r([1-9][0-9]{0,5}))?$')
def parse_download_id(value):
    """(guid, attempt) of an id made by download_id, or None."""
    found=_DOWNLOAD_ID.fullmatch(value) if isinstance(value,str) else None
    return (found.group(1),int(found.group(2) or 0)) if found else None


async def enqueue(conn,account,request_id,guid,category,allow_unresolved=False):
    if (type(account) is not int or account<=0 or type(request_id) is not int or request_id<=0
            or not isinstance(guid,str) or not _GUID.fullmatch(guid)):
        raise ValueError('invalid bot download')
    category=(category or '')[:40] or None
    async with conn.transaction():
        row=await conn.fetchrow(f'''SELECT r.id,r.state,r.download_state,r.local_path,r.file_size FROM bot_media_requests r WHERE r.id=$1 AND r.account_id=$2
            AND r.release_guid=$3 AND ((r.state='ready' AND r.file_unique_id IS NOT NULL
            AND r.media_verified_at>now()-interval '45 days'
            AND EXISTS(SELECT 1 FROM bot_index_bots b JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id
                WHERE b.bot_id=r.bot_id AND b.verified AND b.health='live' AND sub.account_id=r.account_id
                  AND b.health_generation=r.verified_bot_generation)
            AND (EXISTS(SELECT 1 FROM bot_index_resources x JOIN bot_index_origins o
                ON o.bot_id=x.bot_id AND o.start_payload=x.start_payload JOIN bot_index_public_sources s
                ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id
                WHERE x.bot_id=r.bot_id AND x.start_payload=r.start_payload AND x.health<>'dead'
                  AND o.chat_id=r.verified_chat_id AND o.sender_id=r.verified_sender_id
                  AND o.message_id=r.verified_message_id AND s.source_generation=r.verified_source_generation)
                 OR {bot_direct_local.eligible_sql('r')}))
              OR ($4::boolean AND r.state IN ('pending','running','skipped') AND
                   ({bot_direct_local.candidate_sql('r',False)} OR {bot_direct_local.mirror_candidate_sql('r')} OR
                    (NOT r.direct_origin AND NOT r.mirror_origin AND EXISTS(SELECT 1 FROM bot_index_resources x
                       JOIN bot_index_origins o ON o.bot_id=x.bot_id AND o.start_payload=x.start_payload
                       JOIN bot_index_public_sources s ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id
                       JOIN bot_index_bots b ON b.bot_id=x.bot_id AND b.verified AND b.health='live'
                       JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id AND sub.account_id=r.account_id
                       WHERE x.bot_id=r.bot_id AND x.start_payload=r.start_payload AND x.title=r.source_title AND x.health<>'dead')))))
            FOR UPDATE OF r''',request_id,account,guid,allow_unresolved)
        if not row: return False
        cached=False
        if row['download_state']=='ready' and isinstance(row['local_path'],str):
            base=os.path.realpath('/downloads'); path=os.path.realpath(os.path.join(base,row['local_path']))
            parent=os.path.dirname(path)
            cached=(os.path.dirname(parent)==base and os.path.basename(parent).startswith('.tgarr-bot-')
                    and os.path.basename(path)=='media' and os.path.isfile(path)
                    and (row['file_size'] is None or os.path.getsize(path)==row['file_size']))
        existing=await conn.fetchrow('SELECT state,output_path,release_guid FROM bot_arr_jobs WHERE request_id=$1 FOR UPDATE',request_id)
        completed=bool(existing and existing['state']=='completed' and existing['output_path']
                       and existing['release_guid']==guid and os.path.isfile(existing['output_path']))
        await conn.execute('''INSERT INTO bot_arr_jobs(request_id,account_id,release_guid,category)
            VALUES($1,$2,$3,$4) ON CONFLICT(request_id) DO UPDATE SET category=COALESCE(EXCLUDED.category,bot_arr_jobs.category),
            state=CASE WHEN bot_arr_jobs.state='downloading' THEN 'downloading' WHEN $5 THEN 'completed' ELSE 'pending' END,
            release_guid=EXCLUDED.release_guid,
            attempt=bot_arr_jobs.attempt+CASE WHEN bot_arr_jobs.state IN ('failed','cancelled') THEN 1 ELSE 0 END,
            output_path=CASE WHEN $5 THEN bot_arr_jobs.output_path ELSE NULL END,
            hidden=false,requested_at=now()''',request_id,account,guid,category,completed)
        await conn.execute('''UPDATE bot_media_requests SET download_persistent=true,
            verification_retry_after=CASE WHEN state='skipped' THEN NULL ELSE verification_retry_after END,
            state=CASE WHEN state='skipped' THEN 'pending' ELSE state END,auto_index=false,
            download_state=CASE WHEN $3 THEN 'ready' ELSE 'pending' END,
            download_wanted_at=now(),download_updated_at=now() WHERE id=$1 AND account_id=$2
              AND NOT EXISTS(SELECT 1 FROM bot_arr_jobs j WHERE j.request_id=$1 AND j.state IN ('completed','downloading'))''',request_id,account,cached)
    return True
