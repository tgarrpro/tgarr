"""Crash-safe application and scheduling for verified registry buckets."""
import datetime
import random
import time
import uuid
import registry_snapshot_sync as snapshot

HEX='0123456789abcdef'

async def ensure_schema(conn):
    await conn.execute('''ALTER TABLE discovered ADD COLUMN IF NOT EXISTS registry_available BOOLEAN NOT NULL DEFAULT TRUE;
      CREATE TABLE IF NOT EXISTS registry_snapshot_queue(
        audience TEXT NOT NULL, prefix TEXT NOT NULL, digest TEXT,
        next_check_at TIMESTAMPTZ NOT NULL DEFAULT now(), lease_token UUID, lease_until TIMESTAMPTZ, PRIMARY KEY(audience,prefix));
      ALTER TABLE registry_snapshot_queue ADD COLUMN IF NOT EXISTS lease_token UUID;
      ALTER TABLE registry_snapshot_queue ADD COLUMN IF NOT EXISTS lease_until TIMESTAMPTZ''')
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',824193314)
        for audience in ('sfw','nsfw'):
            await conn.execute("""INSERT INTO registry_snapshot_queue(audience,prefix)
                SELECT $1,'' WHERE NOT EXISTS(SELECT 1 FROM registry_snapshot_queue WHERE audience=$1)
                ON CONFLICT DO NOTHING""",audience)


def _time(value):
    if value is None:return None
    if not isinstance(value,str):raise ValueError('invalid time')
    out=datetime.datetime.fromisoformat(value.replace('Z','+00:00'))
    if out.tzinfo is None:raise ValueError('time lacks timezone')
    return out


async def split(conn,audience,prefix,token):
    if audience not in ('sfw','nsfw') or len(prefix)>=8:raise ValueError('invalid split')
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)', 824193314)
        count=await conn.fetchval('SELECT count(*) FROM registry_snapshot_queue WHERE audience=$1',audience)
        if count+15>65536:raise ValueError('snapshot queue limit')
        old=await conn.fetchval('DELETE FROM registry_snapshot_queue WHERE audience=$1 AND prefix=$2 AND lease_token=$3 RETURNING true',audience,prefix,token)
        if not old:return False
        await conn.executemany('INSERT INTO registry_snapshot_queue(audience,prefix) VALUES($1,$2) ON CONFLICT DO NOTHING',[(audience,prefix+c) for c in HEX])
    return True


async def apply(conn,audience,prefix,response,token):
    rows=snapshot.validate_bucket(response,prefix,audience)
    arguments=[]
    for r in rows:
        arguments.append((r['username'],r.get('title'),r.get('members_count'),r.get('media_count'),audience,
          r.get('language'),r.get('category'),r.get('distinct_contributors',0),r.get('verified',False),
          r.get('release_files'),r.get('video_files'),r.get('book_files'),r.get('audio_files'),_time(r.get('last_file_at'))))
    names=[r['username'] for r in rows]
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',824193314)
        exists=await conn.fetchval('SELECT EXISTS(SELECT 1 FROM registry_snapshot_queue WHERE audience=$1 AND prefix=$2 AND lease_token=$3)',audience,prefix,token)
        if not exists:return False
        await conn.executemany('''INSERT INTO discovered(username,title,members_count,media_count,audience,language,category,
            distinct_contributors,verified,release_files,video_files,book_files,audio_files,last_file_at,registry_available,dismissed)
          SELECT $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,TRUE,
            EXISTS(SELECT 1 FROM discovered old WHERE lower(old.username COLLATE "C")=lower($1 COLLATE "C") AND old.dismissed)
          ON CONFLICT(username) DO UPDATE SET title=excluded.title,members_count=excluded.members_count,
            media_count=excluded.media_count,audience=excluded.audience,language=excluded.language,category=excluded.category,
            distinct_contributors=excluded.distinct_contributors,verified=excluded.verified,release_files=excluded.release_files,
            video_files=excluded.video_files,book_files=excluded.book_files,audio_files=excluded.audio_files,
            last_file_at=excluded.last_file_at,registry_available=true,last_pulled_at=now()''',arguments)
        await conn.execute('''UPDATE discovered SET registry_available=false
          WHERE audience=$1 AND md5(lower(username COLLATE "C")) LIKE $2 AND NOT(username=ANY($3::text[]))''',audience,prefix+'%',names)
        await conn.execute('''UPDATE registry_snapshot_queue SET digest=$3,next_check_at=now()+interval '1 day',lease_token=NULL,lease_until=NULL
          WHERE audience=$1 AND prefix=$2''',audience,prefix,response['digest'])
    return True


async def claim(conn,adult=False):
    token=uuid.uuid4()
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',824193314)
        row=await conn.fetchrow("""SELECT audience,prefix,digest FROM registry_snapshot_queue
            WHERE (audience='sfw' OR $1::boolean) AND next_check_at<=now()
              AND (lease_until IS NULL OR lease_until<now())
            ORDER BY next_check_at,length(prefix),prefix,audience FOR UPDATE SKIP LOCKED LIMIT 1""",adult)
        if row is None:return None
        await conn.execute("""UPDATE registry_snapshot_queue SET lease_token=$3,lease_until=now()+interval '5 minutes'
            WHERE audience=$1 AND prefix=$2""",row['audience'],row['prefix'],token)
        return dict(row),token


async def release(conn,audience,prefix,token,delay_seconds=3600):
    if type(delay_seconds) is not int or not 1<=delay_seconds<=86400:raise ValueError('invalid delay')
    await conn.execute("""UPDATE registry_snapshot_queue SET lease_token=NULL,lease_until=NULL,
        next_check_at=now()+$4*interval '1 second'
        WHERE audience=$1 AND prefix=$2 AND lease_token=$3""",audience,prefix,token,delay_seconds)


async def unchanged(conn,audience,prefix,digest,token):
    # A conditional response applies only to the exact previously committed digest and lease.
    return bool(await conn.fetchval("""UPDATE registry_snapshot_queue SET next_check_at=now()+interval '1 day',
        lease_token=NULL,lease_until=NULL WHERE audience=$1 AND prefix=$2 AND digest=$3 AND lease_token=$4 RETURNING TRUE""",
        audience,prefix,digest,token))


async def run_round(pool,base_url,user_agent,adult,limit,max_requests=8):
    import registry_snapshot_fetch
    if type(max_requests) is not int or not 1<=max_requests<=8:raise ValueError('invalid request count')
    async with pool.acquire() as conn:
        retry_value=await conn.fetchval("SELECT value FROM config WHERE key='registry_snapshot_retry_after'")
    try:retry_at=int(retry_value or 0)
    except (TypeError,ValueError):retry_at=0
    if time.time()<retry_at<=time.time()+86400:return 'backoff',0
    completed=0
    for _ in range(max_requests):
        async with pool.acquire() as conn:
            task=await claim(conn,adult)
        if task is None:return 'idle',completed
        row,token=task
        audience,prefix,digest=row['audience'],row['prefix'],row['digest']
        try:
            status,result=await registry_snapshot_fetch.fetch(pool,base_url,user_agent,audience,prefix,digest,limit)
            async with pool.acquire() as conn:
                if status=='unchanged':
                    if not await unchanged(conn,audience,prefix,digest,token):return 'stale',completed
                elif status=='ok':
                    if (isinstance(result,dict) and result.get('complete') is False
                        and result.get('split') is True and result.get('prefix')==prefix):
                        if not await split(conn,audience,prefix,token):return 'stale',completed
                    elif not await apply(conn,audience,prefix,result,token):return 'stale',completed
                else:
                    if status=='backoff':
                        seconds=min(86400,int(result)+int(random.uniform(0,21600)))
                        await conn.execute("""INSERT INTO config(key,value) VALUES('registry_snapshot_retry_after',$1)
                            ON CONFLICT(key) DO UPDATE SET value=$1,updated_at=NOW()""",str(int(time.time()+seconds)))
                    else:
                        seconds=3600 if status!='budget' else 43200
                    await release(conn,audience,prefix,token,seconds)
                    return status,completed
            completed+=1
        except Exception:
            async with pool.acquire() as conn:await release(conn,audience,prefix,token)
            return 'error',completed
    return 'ok',completed
