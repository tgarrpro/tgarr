"""The daily share around whole-window reports to an older registry (real PostgreSQL)."""
import asyncio,asyncpg,os
import upload_budget,usenet_outbox


async def main():
    c=await asyncpg.connect(os.environ['DB_DSN'])
    try:
        await c.execute('''CREATE TEMP TABLE federation_upload_budget(utc_day DATE PRIMARY KEY,
            reserved_bytes BIGINT NOT NULL CHECK (reserved_bytes >= 0),bot_reserved_bytes BIGINT NOT NULL DEFAULT 0)''')
        await c.execute('''CREATE TEMP TABLE usenet_upload_budget(utc_day DATE PRIMARY KEY,
            reserved_bytes BIGINT NOT NULL CHECK (reserved_bytes >= 0))''')
        limit=4*1024*1024;share=limit//4
        async def used():
            return (await c.fetchval('SELECT reserved_bytes FROM usenet_upload_budget') or 0,
                    await c.fetchval('SELECT reserved_bytes FROM federation_upload_budget') or 0)
        assert await usenet_outbox.legacy_room(c,limit)==share
        assert await usenet_outbox.legacy_charge(c,100_000,limit)==100_000
        assert await used()==(100_000,100_000)
        assert await usenet_outbox.legacy_room(c,limit)==share-100_000
        # a report larger than what is left: counted up to the ceiling, never past it
        assert await usenet_outbox.legacy_charge(c,5_000_000,limit)==share-100_000
        assert await used()==(share,share)
        assert await usenet_outbox.legacy_room(c,limit)==0
        assert await usenet_outbox.legacy_charge(c,1,limit)==0
        assert await used()==(share,share)
        assert await usenet_outbox.legacy_room(c,limit)<usenet_outbox.LEGACY_FLOOR      # no window is taken now
        # the shared budget spent by others leaves nothing for Usenet either
        await c.execute('TRUNCATE usenet_upload_budget')
        await c.execute('UPDATE federation_upload_budget SET reserved_bytes=$1',limit)
        assert await usenet_outbox.legacy_room(c,limit)==0
        assert await usenet_outbox.legacy_charge(c,10,limit)==0
        # repeated charges stop at the share
        await c.execute('TRUNCATE usenet_upload_budget,federation_upload_budget')
        took=[await usenet_outbox.legacy_charge(c,300_000,limit) for _ in range(5)]
        assert sum(took)==share and took[-1]<300_000,took
        for bad in (-1,1.5,None):
            try:await usenet_outbox.legacy_charge(c,bad,limit)
            except ValueError:pass
            else:raise AssertionError('accepted an invalid size')
        print('PASS: old-registry Usenet reports stay inside the daily share and the shared upload budget')
    finally:
        await c.close()

asyncio.run(main())
