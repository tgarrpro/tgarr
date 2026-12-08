"""Bounded, account-local queue for user-initiated public-source queries."""
SCHEMA='''
CREATE TABLE IF NOT EXISTS bot_target_queries (
 id BIGSERIAL PRIMARY KEY,account_id BIGINT NOT NULL,query TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','running','done','deferred')),
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 UNIQUE(account_id,query)
);
ALTER TABLE bot_target_queries ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE bot_target_queries ADD COLUMN IF NOT EXISTS retry_after TIMESTAMPTZ;
CREATE TABLE IF NOT EXISTS bot_target_daily (
 account_id BIGINT NOT NULL,utc_day DATE NOT NULL,requests INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(account_id,utc_day)
);
'''
# Searches queued for the bots in a day. Sonarr's own searches and the person's count together,
# and 20 was used up by Sonarr alone on an ordinary day. The pace of what is sent is kept elsewhere.
DAILY_MAX=2000


def valid_query(query):
    return (isinstance(query,str) and 2<=len(query.strip())<=80 and not any(ord(c)<32 for c in query)
            and sum(c.isalnum() for c in query)>=2)


async def ensure_schema(conn):
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',825013746632)
        await conn.execute(SCHEMA)


async def enqueue(conn,account,query):
    if type(account) is not int or not 0<account<2**63 or not valid_query(query):
        raise ValueError('invalid local query')
    query=query.strip()
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',825013746633)
        previous=await conn.fetchrow('''SELECT state,attempts,updated_at>now()-interval '6 hours' AS recent
            FROM bot_target_queries WHERE account_id=$1 AND query=$2 FOR UPDATE''',account,query)
        if previous and (previous['recent'] or previous['state'] in ('pending','running')
                         or (previous['state']=='deferred' and previous['attempts']<3)): return None
        active=await conn.fetchval("SELECT count(*) FROM bot_target_queries WHERE account_id=$1 AND (state IN ('pending','running') OR (state='deferred' AND attempts<3))",account)
        if active>=20: return None
        used=await conn.fetchval('''INSERT INTO bot_target_daily(account_id,utc_day,requests)
            VALUES($1,(now() AT TIME ZONE 'UTC')::date,1)
            ON CONFLICT(account_id,utc_day) DO UPDATE SET requests=bot_target_daily.requests+1
            WHERE bot_target_daily.requests<$2 RETURNING requests''',account,DAILY_MAX)
        if used is None: return None
        return await conn.fetchval('''INSERT INTO bot_target_queries(account_id,query) VALUES($1,$2)
            ON CONFLICT(account_id,query) DO UPDATE SET state='pending',attempts=0,retry_after=NULL,updated_at=now()
            RETURNING id''',account,query)


async def recover(conn,account):
    await conn.execute('''UPDATE bot_target_queries SET state='deferred',retry_after=now()+interval '5 minutes',updated_at=now()
        WHERE account_id=$1 AND state='running' ''',account)
    await conn.execute('''UPDATE bot_target_queries SET retry_after=now()+interval '5 minutes'
        WHERE account_id=$1 AND state='deferred' AND retry_after IS NULL AND attempts<3''',account)


async def claim(conn,account):
    return await conn.fetchrow('''UPDATE bot_target_queries SET state='running',attempts=attempts+1,updated_at=now()
        WHERE id=(SELECT id FROM bot_target_queries WHERE account_id=$1
          AND (state='pending' OR (state='deferred' AND retry_after<=now() AND attempts<3))
          ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING id,query''',account)


async def finish(conn,account,job,success):
    await conn.execute('''UPDATE bot_target_queries SET
        state=CASE WHEN $3 THEN 'done' ELSE 'deferred' END,
        retry_after=CASE WHEN $3 OR attempts>=3 THEN NULL ELSE now()+make_interval(secs=>300*power(6,attempts-1)::integer) END,
        updated_at=now() WHERE id=$1 AND account_id=$2 AND state='running' ''',job,account,success)
