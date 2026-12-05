import json,tempfile,unittest
from unittest.mock import AsyncMock,patch
from fastapi import FastAPI
import debrid_qbit
from test_debrid_qbit_asgi import request

class Conn:
 async def __aenter__(self): return self
 async def __aexit__(self,*args): pass
 def transaction(self): return self
 async def fetch(self,*args):
  if 'debrid_categories' in args[0]: return [{'name':'tv'}]
  return [{'info_hash':'a'*40,'name':'Example','category':'tv','state':'pending','total_bytes':0,
           'completed_bytes':0,'content_path':None,'created_at':None,'finished_at':None}]
 async def execute(self,*args): return 'INSERT 0 1'
 async def fetchrow(self,*args): return {'total_bytes':100}
class Pool:
 def acquire(self): return Conn()

class Tests(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.cfg={'enabled':True,'username':'sonarr','password':'private-test','provider':'real-debrid','token':'fake-token'}
  self.root=tempfile.TemporaryDirectory()
  async def settings(): return self.cfg
  self.app=FastAPI(); self.app.include_router(debrid_qbit.router(lambda:Pool(),settings,self.root.name))
 async def asyncTearDown(self): self.root.cleanup()
 async def login(self):
  return await request(self.app,'/debrid/api/v2/auth/login','POST',{'username':'sonarr','password':'private-test'})
 async def test_auth_add_magnet_and_hide_private_source(self):
  status,_,body=await request(self.app,'/debrid/api/v2/app/webapiVersion')
  self.assertEqual((status,body),(200,b'2.8.19'))
  self.assertEqual((await request(self.app,'/debrid/api/v2/torrents/info'))[0],403)
  status,headers,body=await self.login(); self.assertEqual((status,body),(200,b'Ok.'))
  cookie=headers[b'set-cookie'].split(b';',1)[0]
  status,_,body=await request(self.app,'/debrid/api/v2/app/preferences',cookie=cookie)
  self.assertEqual(status,200); self.assertEqual(json.loads(body)['save_path'],self.root.name)
  status,_,body=await request(self.app,'/debrid/api/v2/torrents/categories',cookie=cookie)
  self.assertEqual(json.loads(body)['tv']['savePath'],'')
  self.assertEqual((await request(self.app,'/debrid/api/v2/torrents/createCategory','POST',{'category':'tv'},cookie))[0],200)
  with patch.object(debrid_qbit.debrid_storage,'remove') as remove:
   status,_,_=await request(self.app,'/debrid/api/v2/torrents/delete','POST',{'hashes':'a'*40,'deleteFiles':'true'},cookie)
   self.assertEqual(status,200); remove.assert_called_once_with(self.root.name,'a'*40)
  status,_,body=await request(self.app,'/debrid/api/v2/torrents/info',cookie=cookie)
  self.assertEqual(status,200); self.assertEqual(json.loads(body)[0]['hash'],'a'*40)
  self.assertNotIn(b'private-test',body); self.assertNotIn(b'magnet:',body)
  with patch.object(debrid_qbit.debrid_jobs,'enqueue',AsyncMock(return_value='a'*40)) as enqueue:
   status,_,body=await request(self.app,'/debrid/api/v2/torrents/add','POST',{'urls':'magnet:?xt=urn:btih:'+'a'*40,'category':'tv'},cookie)
   self.assertEqual((status,body),(200,b'Ok.')); enqueue.assert_awaited_once()
   status,_,_=await request(self.app,'/debrid/api/v2/torrents/add','POST',{'urls':'http://internal/private'},cookie)
   self.assertEqual(status,400); self.assertEqual(enqueue.await_count,1)
   status,_,_=await request(self.app,'/debrid/api/v2/torrents/add','POST',{'urls':'magnet:?xt=urn:btih:'+'a'*40,'paused':'true'},cookie)
   self.assertEqual(status,400); self.assertEqual(enqueue.await_count,1)
  self.cfg['password']='changed'
  self.assertEqual((await request(self.app,'/debrid/api/v2/torrents/info',cookie=cookie))[0],403)
 async def test_origin_and_login_failure_limit(self):
  status,_,_=await request(self.app,'/debrid/api/v2/auth/login','POST',{'username':'sonarr','password':'private-test'},extra_headers=[(b'origin',b'https://evil.example')])
  self.assertEqual(status,403)
  for _ in range(10):
   self.assertEqual((await request(self.app,'/debrid/api/v2/auth/login','POST',{'username':'wrong','password':'wrong'}))[0],403)
  self.assertEqual((await self.login())[0],429)
 async def test_uploaded_torrent_and_request_limits(self):
  _,headers,_=await self.login(); cookie=headers[b'set-cookie'].split(b';',1)[0]
  info=b'd4:name4:test12:piece lengthi16384e6:pieces20:'+b'x'*20+b'e'
  payload=b'd4:info'+info+b'e'
  body=(b'--abc\r\nContent-Disposition: form-data; name="torrents"; filename="test.torrent"\r\n'
        b'Content-Type: application/x-bittorrent\r\n\r\n'+payload+b'\r\n--abc--\r\n')
  with patch.object(debrid_qbit.debrid_jobs,'enqueue',AsyncMock(return_value='a'*40)) as enqueue:
   status,_,data=await request(self.app,'/debrid/api/v2/torrents/add','POST',cookie=cookie,body=body,
      extra_headers=[(b'content-type',b'multipart/form-data; boundary=abc')])
   self.assertEqual((status,data),(200,b'Ok.')); enqueue.assert_awaited_once()
   status,_,_=await request(self.app,'/debrid/api/v2/torrents/add','POST',cookie=cookie,body=b'x'*(debrid_qbit.MAX_BODY+1))
   self.assertEqual(status,400); self.assertEqual(enqueue.await_count,1)

if __name__=='__main__': unittest.main()
