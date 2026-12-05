"""Account-local provenance for verified direct-bot media.

Direct evidence is never a public channel origin and must never be federated
by this module. Consent and account membership are checked on every use.
"""
import os
SCHEMA='''
CREATE TABLE IF NOT EXISTS bot_direct_permissions (
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,enabled BOOLEAN NOT NULL DEFAULT false,
 adapter TEXT NOT NULL,updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(account_id,bot_id)
);
CREATE TABLE IF NOT EXISTS bot_direct_candidates (
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,start_payload TEXT NOT NULL,title TEXT NOT NULL,
 bot_message_id BIGINT NOT NULL,observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(account_id,bot_id,start_payload)
);
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS direct_origin BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS mirror_origin BOOLEAN NOT NULL DEFAULT false;
'''


async def ensure_schema(conn):
    await conn.execute(SCHEMA)


def candidate_sql(alias='r',verified=True,match_title=True):
    if alias not in ('r','br','q','old'):
        raise ValueError('invalid SQL alias')
    generation=f' AND db.health_generation={alias}.verified_bot_generation' if verified else ''
    title=f' AND dc.title={alias}.source_title' if match_title else ''
    return f'''({alias}.direct_origin AND NOT {alias}.mirror_origin AND EXISTS (
        SELECT 1 FROM bot_direct_candidates dc JOIN bot_direct_permissions dp
          ON dp.account_id=dc.account_id AND dp.bot_id=dc.bot_id AND dp.enabled AND dp.adapter='sotv-v1'
        JOIN bot_index_subscriptions ds ON ds.account_id=dc.account_id AND ds.bot_id=dc.bot_id
        JOIN bot_index_bots db ON db.bot_id=dc.bot_id AND db.verified AND db.health='live'{generation}
        WHERE dc.account_id={alias}.account_id AND dc.bot_id={alias}.bot_id
          AND dc.start_payload={alias}.start_payload{title}
          AND NOT EXISTS(SELECT 1 FROM bot_index_resources dead
            WHERE dead.bot_id=dc.bot_id AND dead.start_payload=dc.start_payload AND dead.health='dead')
          AND EXISTS(SELECT 1 FROM bot_index_bot_aliases da WHERE da.bot_id=dc.bot_id AND da.alias='sotv')
          AND EXISTS(SELECT 1 FROM bot_index_public_sources ps WHERE ps.bot_id=dc.bot_id)))'''


def eligible_sql(alias='r'):
    return f'({candidate_sql(alias,verified=True)} OR {mirror_candidate_sql(alias,verified=True)})'


def mirror_candidate_sql(alias='r',verified=False,match_title=True):
    if alias not in ('r','br','q','old'):raise ValueError('invalid SQL alias')
    if os.environ.get('TGARR_BOT_RESOURCE_MIRROR_ENABLED','').lower() not in ('1','true','yes'):
        return 'false'
    import bot_resource_mirror
    return bot_resource_mirror.candidate_sql(alias,verified,match_title)


def public_candidate_sql(alias='r'):
    if alias not in ('r','br','q','old'):
        raise ValueError('invalid SQL alias')
    return f'''((NOT {alias}.direct_origin AND NOT {alias}.mirror_origin AND EXISTS (
        SELECT 1 FROM bot_index_resources x JOIN bot_index_origins o
          ON o.bot_id=x.bot_id AND o.start_payload=x.start_payload
        JOIN bot_index_public_sources s ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id
        WHERE x.bot_id={alias}.bot_id AND x.start_payload={alias}.start_payload AND x.health<>'dead'))
        OR {mirror_candidate_sql(alias)})'''
