"""Local fake-provider integration; no real service or private data used."""
import asyncio
import json
import os
import tempfile
import asyncpg
from fastapi import FastAPI
from unittest.mock import AsyncMock,patch
import debrid_jobs
import debrid_config
import debrid_alldebrid
import debrid_torbox
import debrid_premiumize
import debrid_qbit
import debrid_worker
from debrid_real import ProviderError
from test_debrid_qbit_asgi import request


class Context:
 def __init__(self,conn): self.conn=conn
 async def __aenter__(self): return self.conn
 async def __aexit__(self,*args): pass


class Pool:
 def __init__(self,conn): self.conn=conn
 def acquire(self): return Context(self.conn)


async def main():
 conn=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  await conn.execute('''CREATE TEMP TABLE debrid_jobs(info_hash text primary key,magnet text,torrent bytea,category text,name text,
   state text default 'pending',provider_id text,retry_after timestamptz,created_at timestamptz default now(),updated_at timestamptz default now());
   CREATE TEMP TABLE debrid_categories(name text primary key,created_at timestamptz default now());
   CREATE TEMP TABLE debrid_job_attempts(info_hash text,provider text,account_fingerprint text,
    rejected_at timestamptz default now(),primary key(info_hash,provider,account_fingerprint))''')
  await debrid_jobs.ensure_schema(conn)
  pool=Pool(conn); h='a'*40
  cfg={'enabled':True,'username':'sonarr','password':'test-password','provider':'real-debrid','token':'fake-token'}
  async def settings(): return cfg
  binding=debrid_config.binding(await settings())
  class Provider:
   async def add_magnet(self,magnet): return 'ABC'
   async def info(self,ident,expected_hash=None): return {'id':ident,'hash':h,'status':'downloaded','filename':'Example.Show.S01E01',
     'files':[{'id':1,'path':'/Example.Show.S01E01.mkv','bytes':3,'selected':1}],
     'links':['https://files.example/private']}
   async def unrestrict(self,link): return {'filesize':3,'download':'https://files.example/temporary'}
  def transfer(url,output,expected_size,stop=None,offset=0,validator=None,on_validator=None):
   assert stop is not None and offset==0
   if on_validator: on_validator(None)
   return output.write(b'abc')
  with tempfile.TemporaryDirectory() as root:
   app=FastAPI(); app.include_router(debrid_qbit.router(lambda:pool,settings,root))
   assert (await request(app,'/debrid/api/v2/app/webapiVersion'))[0]==200
   status,headers,body=await request(app,'/debrid/api/v2/auth/login','POST',{'username':'sonarr','password':'test-password'})
   assert status==200 and body==b'Ok.'; cookie=headers[b'set-cookie'].split(b';',1)[0]
   assert (await request(app,'/debrid/api/v2/torrents/createCategory','POST',{'category':'tv'},cookie))[0]==200
   assert (await request(app,'/debrid/api/v2/torrents/add','POST',{'category':'tv','urls':'magnet:?xt=urn:btih:'+h},cookie))[0]==200
   provider=Provider()
   assert await debrid_worker.submit_once(pool,provider,binding)=='waiting'
   assert await debrid_worker.poll_once(pool,provider,binding)=='ready'
   assert await debrid_worker.download_once(pool,provider,root,transfer,binding=binding)=='completed'
   status,_,body=await request(app,'/debrid/api/v2/torrents/info',cookie=cookie)
   assert status==200; item=json.loads(body)[0]
   assert item['hash']==h and item['name']=='Example.Show.S01E01' and item['state']=='pausedUP'
   assert item['ratio_limit']==0 and item['progress']==1 and item['category']=='tv'
   with open(item['content_path'],'rb') as f: assert f.read()==b'abc'
   assert (await request(app,'/debrid/api/v2/torrents/delete','POST',{'hashes':h,'deleteFiles':'true'},cookie))[0]==200
   assert not os.path.exists(item['content_path'])
   assert await conn.fetchval('SELECT state FROM debrid_jobs WHERE info_hash=$1',h)=='deleted'
   # A second provider has its own credential binding and response format.
   cfg.update(provider='alldebrid',token='other-fake-token'); h2='b'*40
   binding2=debrid_config.binding(cfg)
   class Response:
    def __init__(self,data): self.data=json.dumps(data).encode()
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def read(self,n): return self.data[:n]
   def opener(req,timeout):
    if req.full_url.endswith('/magnet/upload'):
     data={'magnets':[{'id':42,'hash':h2}]}
    elif req.full_url.endswith('/magnet/status'):
     data={'magnets':[{'id':42,'statusCode':4,'filename':'Other.Show.S01E01',
       'files':[{'n':'Other.Show.S01E01.mkv','s':3,'l':'https://alldebrid.com/f/test'}]}]}
    elif req.full_url.endswith('/link/unlock'):
     data={'link':'https://files.example/test','filesize':3}
    else: raise AssertionError('unexpected fake provider request')
    return Response({'status':'success','data':data})
   ad=debrid_alldebrid.AllDebrid('other-fake-token',opener)
   assert (await request(app,'/debrid/api/v2/torrents/add','POST',{'category':'tv','urls':'magnet:?xt=urn:btih:'+h2},cookie))[0]==200
   assert await debrid_worker.submit_once(pool,ad,binding2)=='waiting'
   assert await debrid_worker.poll_once(pool,ad,binding2)=='ready'
   assert await debrid_worker.download_once(pool,ad,root,transfer,binding=binding2)=='completed'
   status,_,body=await request(app,'/debrid/api/v2/torrents/info',cookie=cookie)
   assert status==200; item=json.loads(body)[0]
   assert item['hash']==h2 and item['state']=='pausedUP'
   with open(item['content_path'],'rb') as f: assert f.read()==b'abc'
   cfg.update(provider='torbox',token='torbox-fake-token'); h3='c'*40
   binding3=debrid_config.binding(cfg)
   def torbox_opener(req,timeout):
    if '/createtorrent' in req.full_url:
     assert b'name="seed"\r\n\r\n3\r\n' in req.data
     data={'torrent_id':43,'hash':h3}
    elif '/mylist' in req.full_url:
     data={'id':43,'hash':h3,'name':'Torbox.Show.S01E01','download_finished':True,'download_present':True,
      'files':[{'id':0,'name':'Torbox.Show.S01E01.mkv','size':3}]}
    elif '/requestdl' in req.full_url: data='https://files.example/test'
    else: raise AssertionError('unexpected fake provider request')
    return Response({'success':True,'data':data})
   tb=debrid_torbox.TorBox('torbox-fake-token',torbox_opener)
   assert (await request(app,'/debrid/api/v2/torrents/add','POST',{'category':'tv','urls':'magnet:?xt=urn:btih:'+h3},cookie))[0]==200
   assert await debrid_worker.submit_once(pool,tb,binding3)=='waiting'
   assert await debrid_worker.poll_once(pool,tb,binding3)=='ready'
   assert await debrid_worker.download_once(pool,tb,root,transfer,binding=binding3)=='completed'
   status,_,body=await request(app,'/debrid/api/v2/torrents/info',cookie=cookie)
   assert status==200; item=json.loads(body)[0]
   assert item['hash']==h3 and item['state']=='pausedUP'
   with open(item['content_path'],'rb') as f: assert f.read()==b'abc'
   cfg.update(provider='premiumize',token='premiumize-fake-token'); h4='f'*40
   binding4=debrid_config.binding(cfg)
   def premiumize_opener(req,timeout):
    url=req.full_url
    if url.endswith('/folder/create'): data={'id':'testfolder'}
    elif url.endswith('/transfer/create'): data={'id':'testtransfer'}
    elif url.endswith('/transfer/list'): data={'transfers':[{'id':'testtransfer','status':'finished','name':'Premium.Show.S01E01'}]}
    elif '/folder/list?' in url: data={'folder_id':'testfolder','content':[{'id':'file1','type':'file','name':'Premium.Show.S01E01.mkv','size':3}]}
    elif '/item/details?' in url: data={'id':'file1','folder_id':'testfolder','size':3,'link':'https://files.example/test'}
    else: raise AssertionError('unexpected fake provider request')
    return Response({'status':'success',**data})
   pm=debrid_premiumize.Premiumize('premiumize-fake-token',premiumize_opener)
   assert (await request(app,'/debrid/api/v2/torrents/add','POST',{'category':'tv','urls':'magnet:?xt=urn:btih:'+h4},cookie))[0]==200
   assert await debrid_worker.submit_once(pool,pm,binding4)=='waiting'
   assert await debrid_worker.poll_once(pool,pm,binding4)=='ready'
   assert await debrid_worker.download_once(pool,pm,root,transfer,binding=binding4)=='completed'
   status,_,body=await request(app,'/debrid/api/v2/torrents/info',cookie=cookie)
   assert status==200; item=json.loads(body)[0]
   assert item['hash']==h4 and item['state']=='pausedUP'
   with open(item['content_path'],'rb') as f: assert f.read()==b'abc'
   cfg.clear(); cfg.update(username='sonarr',password='test-password',providers={
    'alldebrid':{'enabled':True,'token':'other-fake-token'},
    'torbox':{'enabled':True,'token':'torbox-fake-token'}})
   status,_,body=await request(app,'/debrid/api/v2/torrents/info',cookie=cookie)
   assert status==200 and {item['hash'] for item in json.loads(body)}=={h2,h3}
   for h4 in ('d'*40,'e'*40):
    assert (await request(app,'/debrid/api/v2/torrents/add','POST',{'urls':'magnet:?xt=urn:btih:'+h4},cookie))[0]==200
   rows=await conn.fetch('SELECT provider FROM debrid_jobs WHERE info_hash=ANY($1::text[])',['d'*40,'e'*40])
   assert {row['provider'] for row in rows}=={'alldebrid','torbox'}
   ad_pending=await conn.fetchval("SELECT info_hash FROM debrid_jobs WHERE provider='alldebrid' AND state='pending'")
   rejecting=type('Rejecting',(),{'add_magnet':AsyncMock(side_effect=ProviderError(400))})()
   with patch.object(debrid_worker.debrid_config,'load_all',AsyncMock(return_value=cfg)):
    assert await debrid_worker.submit_once(pool,rejecting,binding2)=='pending'
   assert await conn.fetchval('SELECT provider FROM debrid_jobs WHERE info_hash=$1',ad_pending)=='torbox'
   uncertain=type('Uncertain',(),{'add_magnet':AsyncMock(side_effect=ProviderError(None))})()
   assert await debrid_worker.submit_once(pool,uncertain,binding3)=='ambiguous'
   assert await conn.fetchval("SELECT count(*) FROM debrid_job_attempts WHERE provider='torbox'")==0
   cfg['providers']['alldebrid']['enabled']=False
   await conn.execute("UPDATE debrid_jobs SET state='waiting' WHERE info_hash=$1",h2)
   status,_,body=await request(app,'/debrid/api/v2/torrents/info',cookie=cookie)
   shown={item['hash']:item for item in json.loads(body)}
   assert status==200 and shown[h2]['state']=='pausedDL'
  print('PASS: qBittorrent login, category, submit, fake provider, local import path and removal')
 finally: await conn.close()


asyncio.run(main())
