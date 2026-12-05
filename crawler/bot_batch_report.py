"""Budgeted corroboration of locally indexed public-message bot resources.

The first client stages public metadata; another client sends only a digest.
No bot is contacted, and unacknowledged local origins are never discarded.
"""
import asyncio
import json
import random
import time
import bot_batch_capability
import bot_batch_protocol
import bot_resource_report
import upload_budget
from bot_resource_verify import budgeted_post

MAX_GROUPS=20
MAX_ENTRIES=200
MAX_GROUP_JSON=24000
MAX_BATCHES=100
INTERVAL=24*3600

async def _groups(pool,account):
    async with pool.acquire() as conn:
        keys=await conn.fetch('''SELECT DISTINCT ON (o.bot_id,o.chat_id,o.sender_id,o.message_id)
          o.bot_id,o.chat_id,o.sender_id,o.message_id,b.health_generation AS bot_generation,s.source_generation
          FROM bot_index_origins o JOIN bot_index_resources r ON r.bot_id=o.bot_id AND r.start_payload=o.start_payload AND r.health<>'dead'
          JOIN bot_index_bots b ON b.bot_id=o.bot_id AND b.verified AND b.health='live' AND b.verification_scope='central'
          JOIN bot_index_public_sources s ON s.bot_id=o.bot_id AND s.chat_id=o.chat_id AND s.sender_id=o.sender_id AND s.source_scope='central'
          JOIN bot_index_subscriptions sub ON sub.bot_id=o.bot_id AND sub.account_id=$1
          JOIN bot_account_dialogs d ON d.bot_id=o.bot_id AND d.account_id=sub.account_id
          WHERE o.observed_title IS NOT NULL AND o.central_reported_at IS NULL
            AND (o.central_retry_after IS NULL OR o.central_retry_after<=now())
          ORDER BY o.bot_id,o.chat_id,o.sender_id,o.message_id,o.observed_at LIMIT $2''',account,MAX_GROUPS)
        groups=[]
        for key in keys:
            rows=await conn.fetch('''SELECT o.bot_id,o.start_payload,o.chat_id,o.sender_id,o.message_id,o.observed_title AS title
              FROM bot_index_origins o JOIN bot_index_resources r ON r.bot_id=o.bot_id AND r.start_payload=o.start_payload AND r.health<>'dead'
              WHERE o.bot_id=$1 AND o.chat_id=$2 AND o.sender_id=$3 AND o.message_id=$4 AND o.observed_title IS NOT NULL
                AND o.central_reported_at IS NULL AND (o.central_retry_after IS NULL OR o.central_retry_after<=now())
              ORDER BY o.start_payload LIMIT 50''',key['bot_id'],key['chat_id'],key['sender_id'],key['message_id'])
            safe=[]
            for row in rows:
                value=(row['bot_id'],row['start_payload'],row['chat_id'],row['sender_id'],row['message_id'],row['title'])
                try:bot_batch_protocol.canonical([value])
                except ValueError:
                    await conn.execute('''UPDATE bot_index_origins SET central_retry_after=now()+interval '7 days'
                      WHERE bot_id=$1 AND start_payload=$2 AND chat_id=$3 AND sender_id=$4 AND message_id=$5''',*value[:5])
                    continue
                safe.append(value)
            while safe and len(json.dumps(safe,ensure_ascii=True,separators=(',',':')).encode('ascii'))>MAX_GROUP_JSON:
                safe.pop()
            if not safe:continue
            source,digest,payload=bot_batch_protocol.wire(safe)
            groups.append({'source':source,'digest':digest,'entries':payload,'rows':safe,
                           'bot_generation':key['bot_generation'],'source_generation':key['source_generation']})
    return groups

async def _mark(pool,account,group,flags=None):
    async with pool.acquire() as conn,conn.transaction():
        live=await conn.fetchval('''SELECT 1 FROM bot_index_bots b JOIN bot_index_public_sources s ON s.bot_id=b.bot_id
          JOIN bot_index_subscriptions sub ON sub.bot_id=b.bot_id AND sub.account_id=$1
          WHERE b.bot_id=$2 AND b.verified AND b.health='live' AND b.verification_scope='central' AND b.health_generation=$5
            AND s.chat_id=$3 AND s.sender_id=$4 AND s.source_scope='central' AND s.source_generation=$6 FOR SHARE OF b,s,sub''',
          account,group['source'][0],group['source'][1],group['source'][2],group['bot_generation'],group['source_generation'])
        if not live:return 0
        accepted=0
        for idx,row in enumerate(group['rows']):
            ok=bool(flags is not None and flags[idx])
            changed=await conn.fetchval('''UPDATE bot_index_origins o SET
              central_reported_at=CASE WHEN $7 THEN now() ELSE central_reported_at END,
              central_retry_after=CASE WHEN $7 THEN NULL ELSE now()+interval '24 hours' END
              WHERE o.bot_id=$1 AND o.start_payload=$2 AND o.chat_id=$3 AND o.sender_id=$4 AND o.message_id=$5
                AND o.observed_title=$6 AND o.central_reported_at IS NULL
                AND EXISTS(SELECT 1 FROM bot_index_resources r WHERE r.bot_id=o.bot_id AND r.start_payload=o.start_payload AND r.health<>'dead')
              RETURNING 1''',*row,ok)
            if changed and ok:accepted+=1
        return accepted


def _flags(response,group):
    return bot_resource_report.acknowledgement({'status':'ok','count':len(group['rows']),
        'accepted':response.get('accepted')},len(group['rows']))

async def report_once(pool,post,limit,uuid,account):
    if type(account) is not int or not 0<account<2**63:raise ValueError('invalid account')
    groups=await _groups(pool,account)
    if not groups:return 0
    checks=[{'bot_id':g['source'][0],'chat_id':g['source'][1],'sender_id':g['source'][2],
             'message_id':g['source'][3],'digest':g['digest']} for g in groups]
    result=await budgeted_post(pool,post,limit,'/api/v1/bots/index-batches/attest-many',{'instance_uuid':uuid,'batches':checks})
    replies=result.get('results')
    if not isinstance(replies,list) or len(replies)!=len(groups) or any(not isinstance(x,dict) for x in replies):
        raise ValueError('invalid batch attestation reply')
    missing=[];advanced=0
    for group,reply in zip(groups,replies):
        state=reply.get('status')
        if state=='finalized':advanced+=max(1,await _mark(pool,account,group,_flags(reply,group)))
        elif state=='missing':missing.append(group)
        elif state in ('independent-reporter-required','stale'):
            await _mark(pool,account,group);advanced+=1
        else:raise ValueError('unknown batch attestation state')
    pending=[];count=0
    for group in missing:
        if count+len(group['entries'])>MAX_ENTRIES:break
        candidate=pending+[group]
        body={'instance_uuid':uuid,'batches':[{'entries':g['entries']} for g in candidate]}
        if len(json.dumps(body).encode())>64000:break
        pending.append(group);count+=len(group['entries'])
    if pending:
        result=await budgeted_post(pool,post,limit,'/api/v1/bots/index-batches/stage-many',
          {'instance_uuid':uuid,'batches':[{'entries':g['entries']} for g in pending]})
        replies=result.get('results')
        if not isinstance(replies,list) or len(replies)!=len(pending):raise ValueError('invalid staged batch reply')
        for group,reply in zip(pending,replies):
            if reply is None:
                await _mark(pool,account,group);continue
            if not isinstance(reply,dict) or reply.get('digest')!=group['digest']:raise ValueError('invalid batch digest')
            state=reply.get('status')
            if state=='finalized':advanced+=max(1,await _mark(pool,account,group,_flags(reply,group)))
            elif state=='pending':
                await _mark(pool,account,group);advanced+=1
            elif state in ('source-unavailable','capacity'):
                await _mark(pool,account,group)
                if state=='source-unavailable':advanced+=1
            else:raise ValueError('unknown staged batch state')
    return advanced

async def worker(pool,post,limit,account,log):
    await asyncio.sleep(random.uniform(180,600))
    while True:
        try:
            async with pool.acquire() as conn:uuid=await conn.fetchval("SELECT value FROM config WHERE key='instance_uuid'")
            if uuid and await bot_batch_capability.has_sources(pool,account) and await bot_batch_capability.available(pool,post,limit,uuid):
                for batch in range(MAX_BATCHES):
                    if batch and batch%10==0:await asyncio.sleep(60+random.uniform(0,5))
                    if not await report_once(pool,post,limit,uuid,account):break
        except upload_budget.Exhausted:pass
        except Exception as error:log.info('[bot-batch-report] deferred: %s',type(error).__name__)
        await asyncio.sleep(INTERVAL+random.uniform(0,3600))
