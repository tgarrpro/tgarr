"""Bound optional background channel-list downloads per UTC day."""
import uuid

DEFAULT_BYTES=256*1024
MAX_WIRE=64*1024
OVERHEAD=1024
RESERVATION=MAX_WIRE+OVERHEAD


def daily_limit(value):
    try:n=int(value)
    except (TypeError,ValueError):return DEFAULT_BYTES
    return max(0,min(n,2**40))


async def ensure_schema(conn):
    await conn.execute('''CREATE TABLE IF NOT EXISTS federation_download_budget(
        utc_day DATE PRIMARY KEY,reserved_bytes BIGINT NOT NULL CHECK(reserved_bytes>=0));
        CREATE TABLE IF NOT EXISTS federation_download_reservations(
          id UUID PRIMARY KEY,utc_day DATE NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT now())''')
    await conn.execute("DELETE FROM federation_download_reservations WHERE created_at<now()-interval '7 days'")


async def reserve(conn,limit):
    if type(limit) is not int or not 0<=limit<=2**40:raise ValueError('invalid limit')
    token=uuid.uuid4()
    async with conn.transaction():
        day=await conn.fetchval('''INSERT INTO federation_download_budget(utc_day,reserved_bytes)
            SELECT (now() AT TIME ZONE 'UTC')::date,$1::bigint WHERE $1<=$2
            ON CONFLICT(utc_day) DO UPDATE SET reserved_bytes=federation_download_budget.reserved_bytes+$1
            WHERE federation_download_budget.reserved_bytes+$1<=$2 RETURNING utc_day''',RESERVATION,limit)
        if day is None:return None
        await conn.execute('INSERT INTO federation_download_reservations(id,utc_day) VALUES($1,$2)',token,day)
    return token


async def settle(conn,token,wire_bytes):
    if not isinstance(token,uuid.UUID) or type(wire_bytes) is not int or not 0<=wire_bytes<=MAX_WIRE:
        raise ValueError('invalid response size')
    async with conn.transaction():
        day=await conn.fetchval('DELETE FROM federation_download_reservations WHERE id=$1 RETURNING utc_day',token)
        if day is None:return False
        refund=MAX_WIRE-wire_bytes
        await conn.execute('''UPDATE federation_download_budget SET reserved_bytes=reserved_bytes-$2
            WHERE utc_day=$1 AND reserved_bytes >= $2''',day,refund)
    return True
