import asyncio
import gzip
import json
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer

import asyncpg
import bot_resource_transport as transport
import central_download_budget
import upload_budget


class Acquire:
    def __init__(self,conn):self.conn=conn
    async def __aenter__(self):return self.conn
    async def __aexit__(self,*args):pass


class Pool:
    def __init__(self,conn):self.conn=conn
    def acquire(self):return Acquire(self.conn)


class Handler(BaseHTTPRequestHandler):
    calls=[]
    def log_message(self,*args):pass
    def do_GET(self):
        self.calls.append((self.path,self.headers.get('X-Tgarr-Snapshot')))
        if self.path.startswith('/redirect-test'):
            self.send_response(302);self.send_header('Location','/collect');self.end_headers();return
        if self.path.startswith('/bad-test'):
            raw=b'x'*(transport.MAX_BODY+1)
        elif self.path.startswith('/api/v1/bots/resources/capabilities'):
            raw=json.dumps({'status':'ok','protocol':'bot-resource-mirror-v1','max_bots':10,
                            'max_items':20,'max_wire':32768}).encode()
        elif self.path.startswith('/api/v1/bots/resources/delta'):
            raw=json.dumps({'status':'ok','pages':[{'bot_id':7,'items':[],'next':0}],'more':False}).encode()
        elif self.path.startswith('/api/v1/bots/resources/snapshot/page'):
            raw=json.dumps({'status':'ok','anchor':0,'items':[],'next':0,'done':True}).encode()
        else:
            self.send_error(404);return
        data=gzip.compress(raw,mtime=0)
        self.send_response(200);self.send_header('Content-Type','application/json')
        self.send_header('Content-Encoding','gzip');self.send_header('Content-Length',str(len(data)))
        self.end_headers();self.wfile.write(data)


async def main():
    conn=await asyncpg.connect(os.environ['DB_DSN'])
    schema='transport_test_'+uuid.uuid4().hex
    await conn.execute('CREATE SCHEMA "'+schema+'"')
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        await conn.execute('SET search_path TO "'+schema+'"')
        await central_download_budget.ensure_schema(conn)
        await upload_budget.ensure_schema(conn)
        base='http://127.0.0.1:'+str(server.server_port)
        client=transport.Transport(Pool(conn),base,'tgarr-test','test-instance',256*1024,10*1024*1024)
        assert await client.capabilities()
        pages,more=await client.delta([(7,0)])
        assert not more and pages[0]['next']==0
        token=uuid.uuid4()
        assert (await client.snapshot_page(token,0))['done']
        path,header=Handler.calls[-1]
        assert str(token) not in path and header==str(token)
        try:
            await client._request('/redirect-test',token=token)
            raise AssertionError('redirect was followed')
        except transport.FeedError:pass
        assert not any(path.startswith('/collect') for path,_ in Handler.calls)
        downloaded=await conn.fetchval('SELECT reserved_bytes FROM federation_download_budget')
        uploaded=await conn.fetchval('SELECT reserved_bytes FROM federation_upload_budget')
        assert 0<downloaded<16384 and 0<uploaded<16384
        denied=transport.Transport(Pool(conn),base,'tgarr-test','test-instance',0,10*1024*1024)
        count=len(Handler.calls)
        try:
            await denied.capabilities()
            raise AssertionError('download budget ignored')
        except transport.DownloadBudgetExhausted:pass
        assert len(Handler.calls)==count
        try:
            await client._request('/bad-test')
            raise AssertionError('oversized gzip response accepted')
        except ValueError:pass
        after=await conn.fetchval('SELECT reserved_bytes FROM federation_download_budget')
        assert after>=downloaded+central_download_budget.RESERVATION
        print('PASS: background transport caps both budgets, rejects redirects and oversized gzip, and keeps tokens out of URLs')
    finally:
        await asyncio.to_thread(server.shutdown)
        server.server_close();thread.join(timeout=2)
        await conn.execute('SET search_path TO public')
        await conn.execute('DROP SCHEMA "'+schema+'" CASCADE')
        await conn.close()


asyncio.run(main())
