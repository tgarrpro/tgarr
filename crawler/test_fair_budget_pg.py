import asyncio,asyncpg,os,re,uuid
from unittest.mock import patch
import upload_budget as b
async def main():
 schema='tgarr_budget_lab_'+uuid.uuid4().hex
 assert re.fullmatch('tgarr_budget_lab_[0-9a-f]{32}',schema)
 admin=await asyncpg.connect(os.environ['DB_DSN']); pool=None
 try:
  await admin.execute('CREATE SCHEMA "'+schema+'"')
  async def init(conn): await conn.execute('SET search_path TO "'+schema+'"')
  pool=await asyncpg.create_pool(os.environ['DB_DSN'],min_size=1,max_size=20,setup=init)
  async with pool.acquire() as c:
   await c.execute("CREATE TABLE federation_upload_budget(utc_day date primary key,reserved_bytes bigint not null)")
   await c.execute("INSERT INTO federation_upload_budget VALUES ((now() AT TIME ZONE 'UTC')::date,200)")
   await b.ensure_schema(c)
   assert await c.fetchval('SELECT bot_reserved_bytes FROM federation_upload_budget')==0
   with patch.object(b.time,'time',return_value=1):
    assert await b.remaining(c,1000,'general')==550
    assert await b.remaining(c,1000,'bot')==750
    assert await b.reserve(c,550,1000,'general')
    assert not await b.reserve(c,1,1000,'general')
    assert await b.reserve(c,250,1000,'bot')
    assert not await b.reserve(c,1,1000,'bot')
   await c.execute('DELETE FROM federation_upload_budget')
   with patch.object(b.time,'time',return_value=1):
    assert await b.reserve(c,750,1000,'general')
    assert not await b.reserve(c,1,1000,'general')
   with patch.object(b.time,'time',return_value=43200):
    assert await b.reserve(c,250,1000,'general')
   await c.execute('DELETE FROM federation_upload_budget')
  async def take(lane):
   async with pool.acquire() as c:return await b.reserve(c,100,1000,lane)
  with patch.object(b.time,'time',return_value=1):
   results=await asyncio.gather(*(take('general' if i%2 else 'bot') for i in range(100)))
  async with pool.acquire() as c:
   row=await c.fetchrow('SELECT reserved_bytes,bot_reserved_bytes FROM federation_upload_budget')
   assert sum(results)==10 and row['reserved_bytes']==1000 and 250<=row['bot_reserved_bytes']<=750,dict(row)
  print('PASS: legacy migration, reserved shares, idle borrowing and 100 concurrent reservations')
 finally:
  if pool: await pool.close()
  await admin.execute('DROP SCHEMA "'+schema+'" CASCADE')
  await admin.close()
asyncio.run(main())
