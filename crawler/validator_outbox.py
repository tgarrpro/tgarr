"""Durable, bounded retries for background validation contributions."""
import gzip
import hashlib
import json
import upload_budget


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


async def queue(conn, payload):
    raw = encode({'batches':[payload]})
    if len(raw.encode('utf-8')) > 1024 * 1024:
        raise ValueError('validation batch too large')
    return await conn.fetchval('''
        INSERT INTO federation_validator_outbox(id,payload) VALUES(1,$1::jsonb)
        ON CONFLICT(id) DO NOTHING RETURNING id
    ''', raw) is not None


async def flush(pool, limit, post):
    async with pool.acquire() as conn:
        async with conn.transaction():
            payload = await conn.fetchval('SELECT payload::text FROM federation_validator_outbox WHERE id=1 FOR UPDATE')
            if payload is None:
                deferred = await conn.fetchrow('''
                    SELECT digest,payload::text FROM federation_validator_deferred
                    WHERE retry_after<=now() ORDER BY retry_after LIMIT 1 FOR UPDATE SKIP LOCKED
                ''')
                if deferred is None:
                    return 'empty'
                payload = encode({'batches':[json.loads(deferred['payload'])]})
                await conn.execute('INSERT INTO federation_validator_outbox(id,payload) VALUES(1,$1::jsonb)', payload)
                await conn.execute('DELETE FROM federation_validator_deferred WHERE digest=$1', deferred['digest'])
    envelope = json.loads(payload)
    if not isinstance(envelope, dict):
        raise ValueError('invalid validator outbox')
    # Compatibility with the earlier development-only single-payload format.
    batches = envelope.get('batches') if 'batches' in envelope else [envelope]
    if not isinstance(batches, list) or not batches or not isinstance(batches[0], dict):
        raise ValueError('invalid validator outbox')
    batch = batches[0]
    channels = batch.get('channels', [])
    if not isinstance(channels, list) or len(channels) > 500:
        raise ValueError('invalid validator batch')
    body = gzip.compress(encode(batch).encode('utf-8'), compresslevel=5)
    async with pool.acquire() as conn:
        if not await upload_budget.reserve(conn, len(body), limit):
            return 'budget'
    result = await post(body)
    if (not isinstance(result, dict) or result.get('status') != 'ok'
            or type(result.get('accepted')) is not int or type(result.get('rejected')) is not int
            or result['accepted'] < 0 or result['rejected'] < 0
            or result['accepted'] + result['rejected'] != len(channels)):
        raise ValueError('invalid validator acknowledgement')
    remaining = batches[1:]
    deferred_batch = None
    if result['rejected']:
        if len(channels) > 1:
            half = len(channels) // 2
            # The successful endpoint response also applied seed_results.
            remaining = [{**batch, 'channels':part, 'seed_results':[]} for part in
                         (channels[:half], channels[half:])] + remaining
        else:
            deferred_batch = {**batch, 'seed_results':[]}
    async with pool.acquire() as conn:
        async with conn.transaction():
            current = await conn.fetchval('SELECT payload::text FROM federation_validator_outbox WHERE id=1 FOR UPDATE')
            if current is None or json.loads(current) != json.loads(payload):
                raise ValueError('validator outbox changed concurrently')
            if deferred_batch is not None:
                raw = encode(deferred_batch)
                digest = hashlib.sha256(raw.encode('utf-8')).hexdigest()
                await conn.execute('''
                    INSERT INTO federation_validator_deferred(digest,payload,retry_after)
                    VALUES($1,$2::jsonb,now()+INTERVAL '30 days')
                    ON CONFLICT(digest) DO UPDATE SET retry_after=EXCLUDED.retry_after
                ''', digest, raw)
            if remaining:
                await conn.execute('UPDATE federation_validator_outbox SET payload=$1::jsonb WHERE id=1', encode({'batches':remaining}))
            else:
                await conn.execute('DELETE FROM federation_validator_outbox WHERE id=1')
    return 'retry' if remaining else 'sent'
