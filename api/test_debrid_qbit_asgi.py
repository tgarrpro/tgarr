import asyncio,urllib.parse
from unittest.mock import AsyncMock,patch
from fastapi import FastAPI
import debrid_qbit

class Conn:
 async def __aenter__(self): return self
 async def __aexit__(self,*args): pass
 def transaction(self): return self
 async def fetch(self,*args): return []
class Pool:
 def acquire(self): return Conn()

async def request(app,path,method='GET',data=None,cookie=None,body=None,extra_headers=None):
 if body is None: body=urllib.parse.urlencode(data or {}).encode()
 headers=[(b'host',b'testserver')]
 if not extra_headers or not any(k.lower()==b'content-type' for k,v in extra_headers):
  headers.append((b'content-type',b'application/x-www-form-urlencoded'))
 if extra_headers: headers.extend(extra_headers)
 if cookie: headers.append((b'cookie',cookie))
 scope={'type':'http','asgi':{'version':'3.0'},'http_version':'1.1','method':method,'scheme':'http',
        'path':path,'raw_path':path.encode(),'query_string':b'','root_path':'','headers':headers,
        'client':('127.0.0.1',1),'server':('testserver',80)}
 sent=False; result=[]
 async def receive():
  nonlocal sent
  if not sent:
   sent=True; return {'type':'http.request','body':body,'more_body':False}
  return {'type':'http.disconnect'}
 async def send(event): result.append(event)
 await app(scope,receive,send)
 start=next(x for x in result if x['type']=='http.response.start')
 content=b''.join(x.get('body',b'') for x in result if x['type']=='http.response.body')
 return start['status'],dict(start['headers']),content

async def main():
 async def settings(): return {'enabled':True,'username':'sonarr','password':'test-password','provider':'real-debrid','token':'fake-token'}
 app=FastAPI(); app.include_router(debrid_qbit.router(lambda:Pool(),settings,'/downloads'))
 assert (await request(app,'/debrid/api/v2/torrents/info'))[0]==403
 status,headers,body=await request(app,'/debrid/api/v2/auth/login','POST',{'username':'sonarr','password':'test-password'})
 assert status==200 and body==b'Ok.'
 cookie=headers[b'set-cookie'].split(b';',1)[0]
 assert (await request(app,'/debrid/api/v2/torrents/info',cookie=cookie))[0]==200
 with patch.object(debrid_qbit.debrid_jobs,'enqueue',AsyncMock(return_value='a'*40)) as enqueue:
  status,_,body=await request(app,'/debrid/api/v2/torrents/add','POST',{'urls':'magnet:?xt=urn:btih:'+'a'*40},cookie)
  assert status==200 and body==b'Ok.' and enqueue.await_count==1
 print('PASS: installed FastAPI runtime login, session, listing and local magnet queue')
if __name__=='__main__': asyncio.run(main())
