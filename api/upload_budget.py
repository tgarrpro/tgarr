"""Persisted daily cap on background contribution request-body bytes.

Reserve before sending; timeouts remain charged because bytes may have left.
The queue is the caller's responsibility and is never changed here.
"""
DEFAULT_BYTES = 10 * 1024 * 1024
BUDGET_JITTER = 12 * 3600
import gzip
import json
import time


class Exhausted(Exception):
    pass

SCHEMA = '''
CREATE TABLE IF NOT EXISTS federation_upload_budget (
    utc_day DATE PRIMARY KEY,
    reserved_bytes BIGINT NOT NULL CHECK (reserved_bytes >= 0)
);
ALTER TABLE federation_upload_budget ADD COLUMN IF NOT EXISTS bot_reserved_bytes BIGINT NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS federation_resource_rejections (
    message_id BIGINT PRIMARY KEY,
    retry_after TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS federation_channel_state (
    username TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    last_sent_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE federation_channel_state ADD COLUMN IF NOT EXISTS retry_after TIMESTAMPTZ;
CREATE TABLE IF NOT EXISTS federation_seed_rejections (
    username TEXT PRIMARY KEY,
    retry_after TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS federation_validator_outbox (
    id SMALLINT PRIMARY KEY CHECK (id=1),
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS federation_validator_deferred (
    digest TEXT PRIMARY KEY,
    payload JSONB NOT NULL,
    retry_after TIMESTAMPTZ NOT NULL
);
'''


def daily_limit(value):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return DEFAULT_BYTES
    return max(0, min(n, 2**40))


def seconds_until_utc_reset(now=None):
    """Seconds until the daily shared budget becomes available again."""
    now = time.time() if now is None else now
    if not isinstance(now, (int, float)) or isinstance(now, bool) or now < 0:
        raise ValueError('invalid time')
    return 86400 - (now % 86400)


async def ensure_schema(conn):
    await conn.execute(SCHEMA)


def lane_ceiling(limit, now=None):
    """Reserve one quarter for each lane during the first UTC half-day.

    After 12:00 UTC either lane may borrow unused capacity. The total daily
    cap remains absolute; old pre-migration reservations count as general.
    """
    if type(limit) is not int or not 0<=limit<=2**40: raise ValueError('invalid budget')
    now=time.time() if now is None else now
    if not isinstance(now,(int,float)) or isinstance(now,bool) or now<0: raise ValueError('invalid time')
    return limit*3//4 if now%86400<43200 else limit


def seconds_until_budget_window(now=None):
    now=time.time() if now is None else now
    if not isinstance(now,(int,float)) or isinstance(now,bool) or now<0: raise ValueError('invalid time')
    return 43200-(now%43200)


async def remaining(conn,limit,lane='general'):
    if type(limit) is not int or not 0<=limit<=2**40 or lane not in ('general','bot'):
        raise ValueError('invalid budget')
    row=await conn.fetchrow('''SELECT reserved_bytes,bot_reserved_bytes FROM federation_upload_budget
        WHERE utc_day=(now() AT TIME ZONE 'UTC')::date''')
    used=row['reserved_bytes'] if row else 0
    bot=row['bot_reserved_bytes'] if row else 0
    lane_used=bot if lane=='bot' else used-bot
    return max(0,min(limit-used,lane_ceiling(limit)-lane_used))


def fit_resources(payload, room):
    """Largest found prefix whose actual gzip body fits; never drop the rest."""
    if type(room) is not int or room < 0:
        raise ValueError('invalid room')
    resources = payload.get('resources')
    if not isinstance(resources, list) or not resources:
        return 0, b'', b''

    def encode(n):
        raw = json.dumps({**payload, 'resources': resources[:n]}).encode()
        return raw, gzip.compress(raw, compresslevel=5)

    low, high = 1, len(resources)
    best = (0, b'', b'')
    while low <= high:
        mid = (low + high) // 2
        raw, compressed = encode(mid)
        if len(compressed) <= room:
            best = mid, raw, compressed
            low = mid + 1
        else:
            high = mid - 1
    return best


def fit_presence(payload, room):
    """Bound an exact-presence query by its actual compressed request size."""
    entries = payload.get('entries')
    if type(room) is not int or room < 0 or not isinstance(entries, list) or not entries:
        return 0
    low, high, best = 1, len(entries), 0
    while low <= high:
        mid = (low + high) // 2
        raw = json.dumps({**payload, 'entries': entries[:mid]}).encode()
        if len(gzip.compress(raw, compresslevel=5)) <= room:
            best = mid
            low = mid + 1
        else:
            high = mid - 1
    return best


def fit_channel_batches(payload, room):
    """Fit prefixes of channels and seeds; unsent suffixes remain pending."""
    channels, seeds = payload.get('channels'), payload.get('seed_mentions')
    if (type(room) is not int or room < 0 or not isinstance(channels, list)
            or not isinstance(seeds, list)):
        raise ValueError('invalid channel batch')
    a, b = len(channels), len(seeds)
    while a or b:
        raw = json.dumps({**payload, 'channels':channels[:a], 'seed_mentions':seeds[:b]}).encode()
        body = gzip.compress(raw, compresslevel=5)
        if len(body) <= room:
            return a, b, raw, body
        if a >= b and a:
            a //= 2
        else:
            b //= 2
    return 0, 0, b'', b''


async def reserve(conn,amount,limit,lane='general'):
    if (type(amount) is not int or amount<=0 or type(limit) is not int or not 0<=limit<=2**40
            or lane not in ('general','bot')):
        raise ValueError('invalid budget')
    ceiling=lane_ceiling(limit)
    is_bot=lane=='bot'
    row=await conn.fetchval('''
        INSERT INTO federation_upload_budget(utc_day,reserved_bytes,bot_reserved_bytes)
        SELECT (now() AT TIME ZONE 'UTC')::date,$1::bigint,CASE WHEN $3 THEN $1::bigint ELSE 0 END
        WHERE $1::bigint <= $2::bigint AND $1::bigint <= $4::bigint
        ON CONFLICT (utc_day) DO UPDATE SET
          reserved_bytes=federation_upload_budget.reserved_bytes+EXCLUDED.reserved_bytes,
          bot_reserved_bytes=federation_upload_budget.bot_reserved_bytes+EXCLUDED.bot_reserved_bytes
        WHERE federation_upload_budget.reserved_bytes+EXCLUDED.reserved_bytes <= $2::bigint
          AND (CASE WHEN $3 THEN federation_upload_budget.bot_reserved_bytes
                    ELSE federation_upload_budget.reserved_bytes-federation_upload_budget.bot_reserved_bytes END)
              + EXCLUDED.reserved_bytes <= $4::bigint
        RETURNING reserved_bytes
    ''',amount,limit,is_bot,ceiling)
    return row is not None
