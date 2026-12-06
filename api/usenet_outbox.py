"""Durable, bounded and idempotent Usenet contribution batches."""
import gzip,json,logging
import usenet_report_protocol as protocol
MAX_CHUNK=64*1024
MAX_TOTAL=64*1024*1024
MAX_ITEMS=2000


def _wire(body):
    body=dict(body);body['chunk_id']=protocol.chunk_id(body)
    return gzip.compress(json.dumps(body,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode('ascii'),mtime=0)


def build(instance,version,provider,window,grant,stats,posters,cards,empty,max_wire=MAX_CHUNK):
    if not all(isinstance(x,str) and x for x in (instance,version,provider,grant)) or type(window) is not int or window<=0:
        raise ValueError('invalid report identity')
    if type(max_wire) is not int or not 2048<=max_wire<=MAX_CHUNK:raise ValueError('invalid report limit')
    if not isinstance(stats,dict) or not isinstance(posters,list) or not isinstance(cards,list) or type(empty) is not bool:
        raise ValueError('invalid report data')
    seen=set()
    for p in posters:
        if not isinstance(p,dict) or not isinstance(p.get('h'),str) or p['h'] in seen:raise ValueError('invalid poster data')
        seen.add(p['h'])
    base={'instance_uuid':instance,'tgarr_version':version,'provider_key':provider,'window_id':window,
          'lease_grant':grant,'empty':empty}
    groups=[('cards',cards),('posters',posters)];bodies=[];first=True
    for key,items in groups:
        offset=0
        while offset<len(items):
            low,high,best=1,min(MAX_ITEMS,len(items)-offset),None
            while low<=high:
                count=(low+high)//2
                body={**base,'sequence':len(bodies),'stats':stats if first else {},'cards':[], 'posters':[], 'more':True}
                body[key]=items[offset:offset+count]
                if len(_wire(body))<=max_wire-512:best=(count,body);low=count+1
                else:high=count-1
            if best is None:raise ValueError('single report item exceeds chunk limit')
            count,body=best;bodies.append(body);offset+=count;first=False
    if not bodies:bodies=[{**base,'sequence':0,'stats':stats,'cards':[],'posters':[],'more':False}]
    else:bodies[-1]['more']=False
    wires=[_wire(body) for body in bodies]
    if any(len(w)>max_wire for w in wires) or sum(map(len,wires))>MAX_TOTAL:
        raise ValueError('report exceeds outbox limits')
    return wires

async def ensure_schema(conn):
    await conn.execute('''CREATE TABLE IF NOT EXISTS federation_upload_budget(
      utc_day DATE PRIMARY KEY,reserved_bytes BIGINT NOT NULL CHECK(reserved_bytes>=0),
      bot_reserved_bytes BIGINT NOT NULL DEFAULT 0);
      ALTER TABLE federation_upload_budget ADD COLUMN IF NOT EXISTS bot_reserved_bytes BIGINT NOT NULL DEFAULT 0;
      CREATE TABLE IF NOT EXISTS usenet_upload_budget(utc_day DATE PRIMARY KEY,
       reserved_bytes BIGINT NOT NULL CHECK(reserved_bytes>=0));
      CREATE TABLE IF NOT EXISTS usenet_report_outbox(
       window_id BIGINT NOT NULL,sequence INTEGER NOT NULL,wire BYTEA NOT NULL,
       created_at TIMESTAMPTZ NOT NULL DEFAULT now(),retry_after TIMESTAMPTZ,
       lease_token UUID,lease_until TIMESTAMPTZ,attempts INTEGER NOT NULL DEFAULT 0,
       PRIMARY KEY(window_id,sequence))''')


async def stage(conn,window,wires):
    if type(window) is not int or window<=0 or not isinstance(wires,list) or not wires:
        raise ValueError('invalid outbox batch')
    if any(not isinstance(w,bytes) or not 0<len(w)<=MAX_CHUNK for w in wires) or sum(map(len,wires))>MAX_TOTAL:
        raise ValueError('invalid outbox size')
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',825013746650)
        if await conn.fetchval('SELECT EXISTS(SELECT 1 FROM usenet_report_outbox WHERE window_id=$1)',window):return False
        if await conn.fetchval('SELECT count(DISTINCT window_id) FROM usenet_report_outbox')>=4:
            raise ValueError('outbox is full')
        await conn.executemany('INSERT INTO usenet_report_outbox(window_id,sequence,wire) VALUES($1,$2,$3)',
                               [(window,i,w) for i,w in enumerate(wires)])
    return True


async def claim(conn):
    import uuid
    token=uuid.uuid4()
    async with conn.transaction():
        row=await conn.fetchrow('''SELECT o.window_id,o.sequence,o.wire FROM usenet_report_outbox o
          WHERE (o.retry_after IS NULL OR o.retry_after<=now()) AND (o.lease_until IS NULL OR o.lease_until<now())
            AND NOT EXISTS(SELECT 1 FROM usenet_report_outbox earlier
                           WHERE earlier.window_id=o.window_id AND earlier.sequence<o.sequence)
          ORDER BY o.created_at,o.window_id,o.sequence FOR UPDATE SKIP LOCKED LIMIT 1''')
        if not row:return 'idle',None
        await conn.execute('''UPDATE usenet_report_outbox SET lease_token=$3,lease_until=now()+interval '5 minutes',
          attempts=attempts+1 WHERE window_id=$1 AND sequence=$2''',row['window_id'],row['sequence'],token)
        return 'ready',(row['window_id'],row['sequence'],bytes(row['wire']),token)


async def complete(conn,item):
    window,sequence,_,token=item
    return bool(await conn.fetchval('''DELETE FROM usenet_report_outbox
      WHERE window_id=$1 AND sequence=$2 AND lease_token=$3 RETURNING true''',window,sequence,token))


async def defer(conn,item,seconds=3600):
    if type(seconds) is not int or not 1<=seconds<=86400:raise ValueError('invalid retry delay')
    window,sequence,_,token=item
    await conn.execute('''UPDATE usenet_report_outbox SET lease_token=NULL,lease_until=NULL,
      retry_after=now()+$4*interval '1 second' WHERE window_id=$1 AND sequence=$2 AND lease_token=$3''',
      window,sequence,token,seconds)


async def reserve_wire(conn,wire,limit):
    import upload_budget
    if not isinstance(wire,bytes) or not 0<len(wire)<=MAX_CHUNK or type(limit) is not int or not 0<=limit<=2**40:
        raise ValueError('invalid wire budget')
    class NoShare(Exception):pass
    try:
        async with conn.transaction():
            if not await upload_budget.reserve(conn,len(wire),limit):raise NoShare()
            used=await conn.fetchval("""INSERT INTO usenet_upload_budget(utc_day,reserved_bytes)
                SELECT (now() AT TIME ZONE 'UTC')::date,$1::bigint WHERE $1<=$2
                ON CONFLICT(utc_day) DO UPDATE SET reserved_bytes=usenet_upload_budget.reserved_bytes+$1
                WHERE usenet_upload_budget.reserved_bytes+$1<=$2 RETURNING reserved_bytes""",len(wire),limit//4)
            if used is None:raise NoShare()
        return True
    except NoShare:
        return False

# A registry from before the durable protocol (it answers 404 to /usenet/capabilities) still
# takes whole-window reports, as it did for 0.5.19. Those are not chunked or resumable, so the
# daily share is enforced around them: no window is taken unless LEGACY_FLOOR of today's share
# is still free, and what was sent is charged afterwards. One day's Usenet upload to such a
# registry is therefore at most the share plus one window's report.
LEGACY_FLOOR=64*1024


def eligible(windows,durable):
    """The leased windows this install may read: with the durable protocol only those that
    carry a grant; with an older registry every one."""
    if not isinstance(windows,list):return []
    windows=[w for w in windows if isinstance(w,dict)]
    if not durable:return windows
    return [w for w in windows if isinstance(w.get('report_grant'),str) and w['report_grant']]


async def legacy_room(conn,limit):
    """Bytes of today's Usenet share that are still free."""
    import upload_budget
    if type(limit) is not int or not 0<=limit<=2**40:raise ValueError('invalid budget')
    used=await conn.fetchval("""SELECT reserved_bytes FROM usenet_upload_budget
        WHERE utc_day=(now() AT TIME ZONE 'UTC')::date""") or 0
    return max(0,min(limit//4-used,await upload_budget.remaining(conn,limit)))


async def legacy_charge(conn,sent,limit):
    """Count a report that has already left against both budgets, up to what they have left
    (the bytes are gone either way; the counters must never pass their ceilings)."""
    import upload_budget
    if type(sent) is not int or sent<0:raise ValueError('invalid size')
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',825013746642)
        amount=min(sent,await legacy_room(conn,limit))
        if amount<=0 or not await upload_budget.reserve(conn,amount,limit):return 0
        await conn.execute("""INSERT INTO usenet_upload_budget(utc_day,reserved_bytes)
            VALUES((now() AT TIME ZONE 'UTC')::date,$1::bigint)
            ON CONFLICT(utc_day) DO UPDATE SET reserved_bytes=usenet_upload_budget.reserved_bytes+$1""",amount)
    return amount


def decode(wire):
    import zlib
    if not isinstance(wire,bytes) or not 0<len(wire)<=MAX_CHUNK:raise ValueError('invalid report wire')
    decoder=zlib.decompressobj(16+zlib.MAX_WBITS)
    try:raw=decoder.decompress(wire,16*1024*1024+1)
    except zlib.error:raise ValueError('invalid report compression') from None
    if len(raw)>16*1024*1024 or decoder.unconsumed_tail or decoder.unused_data or not decoder.eof:
        raise ValueError('invalid report compression')
    body=json.loads(raw)
    if not isinstance(body,dict) or body.get('chunk_id')!=protocol.chunk_id(body):raise ValueError('invalid report checksum')
    return body


def grant_expiry(token):
    import base64
    if not isinstance(token,str) or len(token)>1024:raise ValueError('invalid grant')
    try:
        part=token.split('.')[0];payload=json.loads(base64.urlsafe_b64decode(part+'='*((-len(part))%4)))
        expires=payload['e']
        if type(expires) is not int or expires<=0:raise ValueError('invalid grant')
        return expires
    except (ValueError,TypeError,KeyError,UnicodeError):raise ValueError('invalid grant') from None


async def update_grant(conn,item,newgrant):
    if not isinstance(newgrant,str) or not newgrant or len(newgrant)>1024:raise ValueError('invalid renewed grant')
    window,sequence,_,token=item
    async with conn.transaction():
        rows=await conn.fetch('SELECT sequence,wire,lease_token FROM usenet_report_outbox WHERE window_id=$1 ORDER BY sequence FOR UPDATE',window)
        if not rows or rows[0]['sequence']!=sequence or rows[0]['lease_token']!=token:return None
        updates=[];current=None
        for row in rows:
            body=decode(bytes(row['wire']));old_id=body['chunk_id'];body['lease_grant']=newgrant
            if protocol.chunk_id(body)!=old_id:raise ValueError('renewal changed report identity')
            wire=_wire(body)
            if len(wire)>MAX_CHUNK:raise ValueError('renewed report too large')
            updates.append((window,row['sequence'],wire))
            if row['sequence']==sequence:current=wire
        await conn.executemany('UPDATE usenet_report_outbox SET wire=$3 WHERE window_id=$1 AND sequence=$2',updates)
    return (window,sequence,current,token)

async def drain_one(pool,limit,post):
    """Send at most one persisted chunk; return without dropping uncertain work."""
    import random,time,upload_budget,usenet_client
    async with pool.acquire() as conn:state,item=await claim(conn)
    if state!='ready':return state
    try:
        body=decode(item[2]);now=time.time()
        if grant_expiry(body.get('lease_grant'))<=now+86400:
            renewal={'instance_uuid':body['instance_uuid'],'provider_key':body['provider_key'],
                     'window_id':body['window_id'],'lease_grant':body['lease_grant']}
            renewal_wire=usenet_client.pack_json(renewal)
            async with pool.acquire() as conn:
                if not await reserve_wire(conn,renewal_wire,limit):
                    delay=min(86400,int(upload_budget.seconds_until_budget_window()+random.uniform(0,upload_budget.BUDGET_JITTER)))
                    await defer(conn,item,max(1,delay));return 'budget'
            response=await post('/api/v1/usenet/renew-grant',renewal_wire)
            grant=response.get('report_grant') if isinstance(response,dict) and response.get('status')=='ok' else None
            if grant_expiry(grant)<=time.time()+3600:raise ValueError('invalid renewed grant')
            async with pool.acquire() as conn:item=await update_grant(conn,item,grant)
            if item is None:return 'stale'
        async with pool.acquire() as conn:
            if not await reserve_wire(conn,item[2],limit):
                delay=min(86400,int(upload_budget.seconds_until_budget_window()+random.uniform(0,upload_budget.BUDGET_JITTER)))
                await defer(conn,item,max(1,delay));return 'budget'
        response=await post('/api/v1/usenet/report',item[2])
        if not isinstance(response,dict) or response.get('status')!='ok':raise ValueError('report not acknowledged')
        async with pool.acquire() as conn:
            return 'sent' if await complete(conn,item) else 'stale'
    except Exception as error:
        logging.getLogger('tgarr').info('[usenet-index] report deferred (%s)',type(error).__name__)
        retry=getattr(error,'retry_after',3600)
        if type(retry) is not int:retry=3600
        retry=max(1,min(86400,retry))
        delay=min(86400,retry+int(random.uniform(0,3600)))
        async with pool.acquire() as conn:await defer(conn,item,delay)
        return 'retry'
