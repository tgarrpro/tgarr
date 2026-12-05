import asyncio,asyncpg,os
import debrid_config as cfg

async def main():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  await c.execute('CREATE TEMP TABLE config(key text primary key,value text,updated_at timestamptz default now())')
  await cfg.save(c,{'enabled':True,'username':'test','password':'test-password','token':'rd-test'})
  previous=await cfg.load_all(c)
  assert previous['providers']['real-debrid']['enabled'] and previous['providers']['real-debrid']['token']=='rd-test'
  body={'username':'test','providers':{name:{'enabled':False} for name in cfg.TOKENS}}
  body['providers']['alldebrid']={'enabled':True,'token':'ad-test'}
  body['providers']['torbox']={'enabled':True,'token':'tb-test'}
  response=await cfg.save_all(c,body)
  assert response['providers']['real-debrid']['configured'] and not response['providers']['real-debrid']['enabled']
  assert 'rd-test' not in str(response) and 'ad-test' not in str(response)
  current=await cfg.load_all(c)
  assert {a['provider'] for a in cfg.active(current)}=={'alldebrid','torbox'}
  body['providers']['real-debrid']={'enabled':True}; body['providers']['alldebrid']={'enabled':False}
  await cfg.save_all(c,body)
  current=await cfg.load_all(c)
  assert current['providers']['alldebrid']['token']=='ad-test'
  assert {a['provider'] for a in cfg.active(current)}=={'real-debrid','torbox'}
  print('PASS: database migration, multi-provider selection, retained and redacted credentials')
 finally: await c.close()
asyncio.run(main())
