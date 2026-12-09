"""Local-only durable Debrid queue; no provider credentials or network I/O."""
import re
import debrid_identity

SCHEMA='''
CREATE TABLE IF NOT EXISTS debrid_jobs (
 info_hash TEXT PRIMARY KEY CHECK (info_hash ~ '^[0-9a-f]{40}$'),
 magnet TEXT,torrent BYTEA,category TEXT,name TEXT,
 state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN
   ('pending','adding','waiting','checking','selecting','ready','downloading','completed','failed','ambiguous','reconciling','paused','deleted')),
 provider_id TEXT,retry_after TIMESTAMPTZ,created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 CHECK ((magnet IS NOT NULL)::int + (torrent IS NOT NULL)::int = 1)
);
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS total_bytes BIGINT;
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS completed_bytes BIGINT NOT NULL DEFAULT 0;
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS content_path TEXT;
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS finished_at TIMESTAMPTZ;
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS deleted_previous_state TEXT;
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS provider TEXT NOT NULL DEFAULT 'real-debrid';
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS account_fingerprint TEXT;
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0;
-- the provider holds the job in its own queue (all of the account's download slots are in use)
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS provider_queued BOOLEAN NOT NULL DEFAULT false;
-- how far the provider's own download has got (percent), and when that last went up
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS provider_progress REAL;
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS provider_bytes BIGINT;
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS provider_stalled BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS progress_at TIMESTAMPTZ;
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS progress_seen_at TIMESTAMPTZ;
-- for tgarr's own shelves (debrid_library.py): the pack's files, those to fetch, whether a
-- person must still choose, and whether what arrived has been put on the shelf
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS files JSONB;
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS chosen JSONB;
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS awaiting_choice BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS in_library BOOLEAN NOT NULL DEFAULT false;
-- the chosen files that are already on the disk, when more of a finished pack are asked for
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS fetched JSONB;
-- when Sonarr and Radarr were told that a failed download failed (arr_link.py)
ALTER TABLE debrid_jobs ADD COLUMN IF NOT EXISTS arr_told_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS debrid_jobs_pending ON debrid_jobs(created_at) WHERE state='pending';
CREATE TABLE IF NOT EXISTS debrid_categories (
 name TEXT PRIMARY KEY CHECK(length(name) BETWEEN 1 AND 100),created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS debrid_job_attempts (
 info_hash TEXT NOT NULL,provider TEXT NOT NULL,account_fingerprint TEXT NOT NULL,
 rejected_at TIMESTAMPTZ NOT NULL DEFAULT now(),PRIMARY KEY(info_hash,provider,account_fingerprint)
);
'''
_ID=re.compile(r'^[A-Za-z0-9_-]{1,384}$')
# An add that may or may not have reached the provider is looked for this many times, fifteen
# minutes apart, before the job is given up as failed (it can then be added again by hand or
# by Sonarr/Radarr). A download that keeps failing is given up after MAX_DOWNLOADS tries.
MAX_RECONCILES=8
MAX_DOWNLOADS=5
# A provider account has a few download slots. A torrent nobody seeds sits in one for ever and
# everything queued behind it waits. A job whose provider download has not moved for
# STALL_BUSY is given up when other jobs of the account are waiting for a slot; one that has
# not moved for STALL_IDLE is given up in any case. Giving up takes it off the provider (the
# slot is free again) and fails the job, so that Sonarr/Radarr look for another release.
STALL_BUSY='2 hours'
# the provider itself calls the torrent stalled (TorBox: "stalled (no seeds)") and others wait
STALL_SAID='30 minutes'
STALL_IDLE='24 hours'
# A download is given up only on the provider's own word: its last answer must be this recent
# and still say the same. A provider that does not answer for hours has not said "no progress".
STALL_HEARD='20 minutes'


async def ensure_schema(conn):
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',825013746640)
        await conn.execute(SCHEMA)
        await conn.execute('''ALTER TABLE debrid_jobs DROP CONSTRAINT IF EXISTS debrid_jobs_state_check;
          ALTER TABLE debrid_jobs ADD CONSTRAINT debrid_jobs_state_check CHECK(state IN
            ('pending','adding','waiting','checking','selecting','ready','downloading','completed','failed','ambiguous','reconciling','paused','deleted'))''')


def _label(value,limit):
    if value is None: return None
    if not isinstance(value,str) or len(value)>limit or any(ord(c)<32 for c in value): raise ValueError('invalid label')
    return value.strip() or None


async def enqueue(conn,*,magnet=None,torrent=None,category=None,name=None,binding=None,allowed_bindings=None):
    if (magnet is None)==(torrent is None): raise ValueError('exactly one source required')
    info_hash=debrid_identity.magnet_hash(magnet) if magnet is not None else debrid_identity.torrent_hash(torrent)
    if magnet is not None: magnet='magnet:'+magnet.split(':',1)[1]
    category,name=_label(category,100),_label(name,500)
    provider,fingerprint=_binding(binding)
    if allowed_bindings is not None:
        if not isinstance(allowed_bindings,list) or not allowed_bindings: raise ValueError('invalid provider accounts')
        for item in allowed_bindings: _binding(item)
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',825013746641)
        existing=await conn.fetchrow('SELECT state,provider_id,deleted_previous_state,provider,account_fingerprint FROM debrid_jobs WHERE info_hash=$1 FOR UPDATE',info_hash)
        if existing:
            previous=(existing['provider'],existing['account_fingerprint'])
            if binding is not None and previous!=binding and (allowed_bindings is None or previous not in allowed_bindings):
                raise ValueError('job belongs to a different provider account')
            was_failed=existing['state']=='failed' or (existing['state']=='deleted' and existing['deleted_previous_state']=='failed')
            if existing['state']=='deleted' or was_failed:
                active=await conn.fetchval("SELECT count(*) FROM debrid_jobs WHERE state NOT IN ('completed','failed','deleted')")
                if active>=200: raise ValueError('queue full')
                # Preserve uncertain provider submissions: re-adding must not
                # create a duplicate remote job after an ambiguous add. A job
                # that failed is different: adding it again is asking for a
                # fresh attempt, and the provider job it had is not reused.
                state=('pending' if was_failed else
                       'ambiguous' if existing['deleted_previous_state']=='ambiguous' else
                       'waiting' if existing['provider_id'] else 'pending')
                await conn.execute('''UPDATE debrid_jobs SET magnet=$2,torrent=$3,category=$4,name=$5,state=$6,
                    provider_id=CASE WHEN $7 THEN NULL ELSE provider_id END,attempts=0,provider_queued=false,
                    provider_progress=NULL,provider_bytes=NULL,provider_stalled=false,progress_at=NULL,progress_seen_at=NULL,
                    files=NULL,chosen=NULL,fetched=NULL,awaiting_choice=false,in_library=false,
                    completed_bytes=0,content_path=NULL,finished_at=NULL,retry_after=NULL,deleted_previous_state=NULL,
                    updated_at=now() WHERE info_hash=$1''',info_hash,magnet,torrent,category,name,state,was_failed)
                await conn.execute('DELETE FROM debrid_job_attempts WHERE info_hash=$1',info_hash)
            return info_hash
        active=await conn.fetchval("SELECT count(*) FROM debrid_jobs WHERE state NOT IN ('completed','failed','deleted')")
        if active>=200: raise ValueError('queue full')
        return await conn.fetchval('''INSERT INTO debrid_jobs(info_hash,magnet,torrent,category,name,provider,account_fingerprint)
            VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING info_hash''',info_hash,magnet,torrent,category,name,provider,fingerprint)


def _binding(binding):
    if binding is None: return 'real-debrid',None
    if (not isinstance(binding,tuple) or len(binding)!=2 or binding[0] not in
        ('real-debrid','alldebrid','premiumize','torbox','debrid-link') or not isinstance(binding[1],str)
        or not re.fullmatch('[0-9a-f]{64}',binding[1])): raise ValueError('invalid provider account')
    return binding


async def claim(conn,binding=None):
    provider,fingerprint=_binding(binding)
    return await conn.fetchrow('''UPDATE debrid_jobs SET state='adding',updated_at=now()
        WHERE info_hash=(SELECT info_hash FROM debrid_jobs WHERE state='pending'
            AND (retry_after IS NULL OR retry_after<=now()) AND ($2::text IS NULL OR provider=$1 AND account_fingerprint=$2)
            ORDER BY created_at,info_hash LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *''',provider,fingerprint)


async def provider_added(conn,info_hash,provider_id):
    if not isinstance(info_hash,str) or not re.fullmatch('[0-9a-f]{40}',info_hash): raise ValueError('invalid hash')
    if not isinstance(provider_id,str) or not _ID.fullmatch(provider_id): raise ValueError('invalid provider id')
    return bool(await conn.fetchval('''UPDATE debrid_jobs SET provider_id=$2,state='waiting',attempts=0,provider_queued=false,updated_at=now()
        WHERE info_hash=$1 AND state='adding' AND provider_id IS NULL RETURNING info_hash''',info_hash,provider_id))


async def add_outcome(conn,info_hash,outcome,retry_seconds=None,queued=False):
    if not isinstance(info_hash,str) or not re.fullmatch('[0-9a-f]{40}',info_hash): raise ValueError('invalid hash')
    if outcome not in ('pending','failed','ambiguous'): raise ValueError('invalid outcome')
    if type(queued) is not bool or (queued and outcome!='ambiguous'): raise ValueError('invalid outcome')
    if outcome=='pending':
        if type(retry_seconds) is not int or not 60<=retry_seconds<=86400: raise ValueError('invalid retry delay')
    elif retry_seconds is not None: raise ValueError('invalid retry delay')
    # queued: the provider took the job into its own queue and gave it no number yet. It is
    # looked for again in five minutes, and adopted once the provider starts it.
    return bool(await conn.fetchval('''UPDATE debrid_jobs SET state=$2,provider_queued=$4,
        retry_after=CASE WHEN $4 THEN now()+interval '5 minutes'
                         WHEN $3::integer IS NULL THEN NULL ELSE now()+make_interval(secs=>$3) END,updated_at=now()
        WHERE info_hash=$1 AND state='adding' AND provider_id IS NULL RETURNING info_hash''',info_hash,outcome,retry_seconds,queued))


async def reject_and_reassign(conn,info_hash,binding,available):
    """Try another enabled account only after a definite provider rejection."""
    provider,fingerprint=_binding(binding)
    if fingerprint is None or not isinstance(available,list): raise ValueError('invalid provider accounts')
    for item in available: _binding(item)
    async with conn.transaction():
        row=await conn.fetchrow('''SELECT state,provider,account_fingerprint,provider_id FROM debrid_jobs
            WHERE info_hash=$1 FOR UPDATE''',info_hash)
        if not row or row['state']!='adding' or row['provider_id'] is not None or (row['provider'],row['account_fingerprint'])!=binding:
            return None
        await conn.execute('''INSERT INTO debrid_job_attempts(info_hash,provider,account_fingerprint)
            VALUES($1,$2,$3) ON CONFLICT DO NOTHING''',info_hash,provider,fingerprint)
        rejected=await conn.fetch('SELECT provider,account_fingerprint FROM debrid_job_attempts WHERE info_hash=$1',info_hash)
        seen={(item['provider'],item['account_fingerprint']) for item in rejected}
        other=next((item for item in available if item not in seen),None)
        if other:
            return await conn.fetchval('''UPDATE debrid_jobs SET provider=$2,account_fingerprint=$3,state='pending',
                retry_after=NULL,updated_at=now() WHERE info_hash=$1 RETURNING state''',info_hash,other[0],other[1])
        return await conn.fetchval("UPDATE debrid_jobs SET state='failed',updated_at=now() WHERE info_hash=$1 RETURNING state",info_hash)


async def recover(conn):
    # Provider may have received the add request before a crash. Never send
    # a second add until an explicit info-hash reconciliation proves it safe.
    await conn.execute("UPDATE debrid_jobs SET state='ambiguous',updated_at=now() WHERE state IN ('adding','reconciling')")
    # Selection is reconciled by reading provider state before another select.
    await conn.execute('''UPDATE debrid_jobs SET state='waiting',retry_after=now()+interval '5 minutes',updated_at=now()
        WHERE state IN ('checking','selecting') AND provider_id IS NOT NULL''')
    await recover_stale_downloads(conn)


async def recover_stale_downloads(conn):
    # A previous worker can still be closing a socket after losing its lease.
    # The live worker heartbeats its job; allow it time to stop before reuse.
    await conn.execute('''UPDATE debrid_jobs SET state='ready',completed_bytes=0,
        retry_after=now()+interval '5 minutes',updated_at=now() WHERE state='downloading'
          AND provider_id IS NOT NULL AND updated_at<now()-interval '2 minutes' ''')


async def claim_ambiguous(conn,binding=None):
    provider,fingerprint=_binding(binding)
    return await conn.fetchrow('''UPDATE debrid_jobs SET state='reconciling',updated_at=now()
        WHERE info_hash=(SELECT info_hash FROM debrid_jobs WHERE state='ambiguous' AND provider_id IS NULL
          AND (retry_after IS NULL OR retry_after<=now()) AND ($2::text IS NULL OR provider=$1 AND account_fingerprint=$2)
          ORDER BY updated_at LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING info_hash''',provider,fingerprint)


async def reconcile_result(conn,info_hash,provider_id=None,absent=False,queued=False):
    """What one look at the provider showed.

    provider_id: exactly one job of this hash is in its list - it is adopted.
    queued: the hash is in the provider's own queue (its download slots are all in use). That
      is a known place to be: the job waits there as long as the provider keeps it, is not
      submitted again, and is adopted when the provider starts it.
    absent: the whole list (and the queue, where there is one) was read and the hash is in
      neither. Seen twice (so at least fifteen minutes after the uncertain add) the add is
      known not to have arrived, and the job is submitted again.
    none of these: still unknown (a list could not be read, was too long, or had the hash more
      than once). After MAX_RECONCILES looks the job is failed instead of waiting for ever.
    """
    if not isinstance(info_hash,str) or not re.fullmatch('[0-9a-f]{40}',info_hash): raise ValueError('invalid hash')
    if provider_id is not None and (not isinstance(provider_id,str) or not _ID.fullmatch(provider_id)):
        raise ValueError('invalid provider id')
    if type(absent) is not bool or type(queued) is not bool or (provider_id is not None)+absent+queued>1:
        raise ValueError('invalid reconciliation')
    return await conn.fetchval('''UPDATE debrid_jobs SET provider_id=$2,provider_queued=$5,
        state=CASE WHEN $2::text IS NOT NULL THEN 'waiting'
                   WHEN $5 THEN 'ambiguous'
                   WHEN $3 AND attempts>=1 THEN 'pending'
                   WHEN attempts+1>=$4 THEN 'failed' ELSE 'ambiguous' END,
        attempts=CASE WHEN $2::text IS NOT NULL OR $5 OR ($3 AND attempts>=1) THEN 0 ELSE attempts+1 END,
        retry_after=CASE WHEN $5 THEN now()+interval '5 minutes'
                         WHEN $2::text IS NOT NULL OR ($3 AND attempts>=1) OR attempts+1>=$4 THEN NULL
                         ELSE now()+interval '15 minutes' END,updated_at=now()
        WHERE info_hash=$1 AND state='reconciling' AND provider_id IS NULL RETURNING state''',
        info_hash,provider_id,absent,MAX_RECONCILES,queued)


async def claim_poll(conn,binding=None):
    provider,fingerprint=_binding(binding)
    return await conn.fetchrow('''UPDATE debrid_jobs SET state='checking',updated_at=now()
        WHERE info_hash=(SELECT info_hash FROM debrid_jobs WHERE state='waiting' AND provider_id IS NOT NULL
          AND (retry_after IS NULL OR retry_after<=now()) AND ($2::text IS NULL OR provider=$1 AND account_fingerprint=$2)
          ORDER BY updated_at LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING info_hash,provider_id,category''',provider,fingerprint)


async def note_progress(conn,info_hash,provider_id,progress,size=None,stalled=False):
    """Remember how far the provider has got, and how large it says the download is; the clock
    starts again each time it gets further."""
    if type(progress) is not float or not 0<=progress<=100: raise ValueError('invalid progress')
    if size is not None and (type(size) is not int or not 0<size<2**63): raise ValueError('invalid size')
    await conn.execute('''UPDATE debrid_jobs SET provider_bytes=COALESCE($4,provider_bytes),provider_stalled=$5,
        progress_seen_at=now(),
        progress_at=CASE WHEN provider_progress IS NULL OR $3>provider_progress OR progress_at IS NULL THEN now() ELSE progress_at END,
        provider_progress=GREATEST(COALESCE(provider_progress,0),$3)
        WHERE info_hash=$1 AND provider_id=$2''',info_hash,provider_id,progress,size,stalled is True)


async def claim_stalled(conn,binding=None):
    """One job whose provider download has stopped moving and whose slot should be given back."""
    provider,fingerprint=_binding(binding)
    return await conn.fetchrow(f'''UPDATE debrid_jobs SET state='checking',updated_at=now()
        WHERE info_hash=(SELECT j.info_hash FROM debrid_jobs j WHERE j.state='waiting' AND j.provider_id IS NOT NULL
          AND j.progress_at IS NOT NULL AND ($2::text IS NULL OR j.provider=$1 AND j.account_fingerprint=$2)
          AND j.progress_seen_at>now()-interval '{STALL_HEARD}'
          AND (j.progress_at<now()-interval '{STALL_IDLE}'
               OR (j.progress_at<now()-interval '{STALL_SAID}' AND (j.provider_stalled
                     OR j.progress_at<now()-interval '{STALL_BUSY}') AND EXISTS(SELECT 1 FROM debrid_jobs w
                     WHERE w.provider_queued AND w.state IN ('ambiguous','reconciling')
                       AND w.provider IS NOT DISTINCT FROM j.provider
                       AND w.account_fingerprint IS NOT DISTINCT FROM j.account_fingerprint)))
          ORDER BY j.progress_at LIMIT 1 FOR UPDATE SKIP LOCKED)
        RETURNING info_hash,provider_id,provider_progress,
                  (extract(epoch FROM now()-progress_at)/3600)::int AS hours''',provider,fingerprint)


async def claim_abandoned(conn,binding=None):
    """One removed job the provider is still working on: its slot is given back too."""
    provider,fingerprint=_binding(binding)
    return await conn.fetchrow('''UPDATE debrid_jobs SET retry_after=now()+interval '1 hour'
        WHERE info_hash=(SELECT info_hash FROM debrid_jobs WHERE state='deleted' AND provider_id IS NOT NULL
          AND deleted_previous_state IN ('waiting','checking','selecting','paused')
          AND (retry_after IS NULL OR retry_after<=now()) AND ($2::text IS NULL OR provider=$1 AND account_fingerprint=$2)
          ORDER BY updated_at LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING info_hash,provider_id''',provider,fingerprint)


async def released(conn,info_hash,provider_id):
    """The provider no longer has the removed job; adding it again starts from nothing."""
    await conn.execute('''UPDATE debrid_jobs SET provider_id=NULL,deleted_previous_state='pending',retry_after=NULL
        WHERE info_hash=$1 AND provider_id=$2 AND state='deleted' ''',info_hash,provider_id)


async def begin_select(conn,info_hash,provider_id):
    return bool(await conn.fetchval('''UPDATE debrid_jobs SET state='selecting',updated_at=now()
        WHERE info_hash=$1 AND provider_id=$2 AND state='checking' RETURNING info_hash''',info_hash,provider_id))


async def poll_outcome(conn,info_hash,provider_id,outcome,seconds=None,total_bytes=None,name=None):
    if outcome not in ('waiting','ready','failed'): raise ValueError('invalid poll outcome')
    if outcome=='waiting':
        if type(seconds) is not int or not 30<=seconds<=86400: raise ValueError('invalid retry delay')
    elif seconds is not None: raise ValueError('invalid retry delay')
    if total_bytes is not None and (type(total_bytes) is not int or not 0<=total_bytes<2**63):
        raise ValueError('invalid size')
    name=_label(name,500)
    return await conn.fetchval('''UPDATE debrid_jobs SET state=$3,total_bytes=COALESCE($5,total_bytes),name=COALESCE(name,$6),
        attempts=CASE WHEN $3='ready' THEN 0 ELSE attempts END,
        retry_after=CASE WHEN $4::integer IS NULL THEN NULL ELSE now()+make_interval(secs=>$4) END,updated_at=now()
        WHERE info_hash=$1 AND provider_id=$2 AND state IN ('checking','selecting') RETURNING state''',
        info_hash,provider_id,outcome,seconds,total_bytes,name)


async def claim_download(conn,binding=None):
    provider,fingerprint=_binding(binding)
    return await conn.fetchrow('''UPDATE debrid_jobs SET state='downloading',completed_bytes=0,updated_at=now()
        WHERE info_hash=(SELECT info_hash FROM debrid_jobs WHERE state='ready' AND provider_id IS NOT NULL
          AND NOT awaiting_choice
          AND (retry_after IS NULL OR retry_after<=now()) AND ($2::text IS NULL OR provider=$1 AND account_fingerprint=$2)
          ORDER BY updated_at LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING info_hash,provider_id,total_bytes,chosen,fetched''',provider,fingerprint)


async def download_progress(conn,info_hash,provider_id,completed):
    if type(completed) is not int or not 0<=completed<2**63: raise ValueError('invalid progress')
    return bool(await conn.fetchval('''UPDATE debrid_jobs SET completed_bytes=$3,updated_at=now()
        WHERE info_hash=$1 AND provider_id=$2 AND state='downloading' AND $3<=total_bytes
        RETURNING info_hash''',info_hash,provider_id,completed))


async def download_heartbeat(conn,info_hash,provider_id):
    return bool(await conn.fetchval('''UPDATE debrid_jobs SET updated_at=now()
        WHERE info_hash=$1 AND provider_id=$2 AND state='downloading' RETURNING info_hash''',info_hash,provider_id))


async def download_outcome(conn,info_hash,provider_id,content_path=None):
    if content_path is not None:
        if not isinstance(content_path,str) or not content_path.startswith('tgarr/debrid-'+info_hash+'/'):
            raise ValueError('invalid content path')
    # a download that did not finish is tried again after fifteen minutes, MAX_DOWNLOADS times in all
    return await conn.fetchval('''UPDATE debrid_jobs SET
        state=CASE WHEN $3::text IS NOT NULL THEN 'completed' WHEN attempts+1>=$4 THEN 'failed' ELSE 'ready' END,
        attempts=CASE WHEN $3::text IS NOT NULL THEN 0 ELSE attempts+1 END,
        retry_after=CASE WHEN $3::text IS NULL AND attempts+1<$4 THEN now()+interval '15 minutes' ELSE NULL END,
        content_path=$3,finished_at=CASE WHEN $3::text IS NULL THEN NULL ELSE now() END,updated_at=now()
        WHERE info_hash=$1 AND provider_id=$2 AND state='downloading'
          AND ($3::text IS NULL OR completed_bytes=total_bytes) RETURNING state''',info_hash,provider_id,content_path,MAX_DOWNLOADS)
