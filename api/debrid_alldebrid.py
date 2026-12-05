"""AllDebrid v4 adapter. Credentials and generated links remain local."""
import asyncio
import json
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request

import debrid_identity
import debrid_manifest
from debrid_real import ProviderError,_NoRedirect

BASE='https://api.alldebrid.com/'
_ID=re.compile(r'^[1-9][0-9]{0,18}$')
_HASH=re.compile(r'^[0-9a-f]{40}$')


def _id(value):
    value=str(value) if type(value) is int else value
    if not isinstance(value,str) or not _ID.fullmatch(value): raise ValueError('invalid provider resource ID')
    return value


def _error(value):
    code=value.get('code') if isinstance(value,dict) else None
    if code in ('AUTH_BAD_APIKEY','AUTH_MISSING_APIKEY','AUTH_BLOCKED'): status=401
    elif code in ('MAGNET_TOO_MANY_ACTIVE','LINK_TOO_MANY_DOWNLOADS'): status=429
    elif code in ('MAGNET_INVALID_URI','MAGNET_INVALID_FILE','MAGNET_MUST_BE_PREMIUM','MUST_BE_PREMIUM'): status=400
    else: status=None
    return ProviderError(status,code)


class AllDebrid:
    def __init__(self,token,opener=None):
        if not isinstance(token,str) or not token or len(token)>1024 or any(ord(c)<32 for c in token):
            raise ValueError('invalid provider credential')
        self._token=token
        self._open=opener or urllib.request.build_opener(_NoRedirect()).open

    def _request(self,path,fields=None,data=None,content_type=None,method='POST'):
        if fields is not None:
            data=urllib.parse.urlencode(fields,doseq=True).encode()
            content_type='application/x-www-form-urlencoded'
        headers={'Authorization':'Bearer '+self._token,'Accept':'application/json'}
        if content_type: headers['Content-Type']=content_type
        req=urllib.request.Request(BASE+path,data=data,headers=headers,method=method)
        try:
            with self._open(req,timeout=20) as response:
                raw=response.read(2_000_001)
                if len(raw)>2_000_000: raise ProviderError(None)
                payload=json.loads(raw)
        except urllib.error.HTTPError as error:
            retry=error.headers.get('Retry-After') if error.headers else None
            status=error.code; error.close(); raise ProviderError(status,retry_after=retry) from None
        except (urllib.error.URLError,TimeoutError,OSError,ValueError,UnicodeError):
            raise ProviderError(None) from None
        if not isinstance(payload,dict): raise ProviderError(None)
        if payload.get('status')!='success':
            raise _error(payload.get('error'))
        if not isinstance(payload.get('data'),dict): raise ProviderError(None)
        return payload['data']

    @staticmethod
    def _added(result,key,expected_hash):
        rows=result.get(key)
        if not isinstance(rows,list) or len(rows)!=1 or not isinstance(rows[0],dict): raise ProviderError(None)
        row=rows[0]
        if row.get('error'): raise _error(row['error'])
        if str(row.get('hash','')).lower()!=expected_hash: raise ProviderError(None)
        try: return _id(row.get('id'))
        except ValueError: raise ProviderError(None) from None

    async def user(self):
        return await asyncio.to_thread(self._request,'v4/user',None,None,None,'GET')

    async def add_magnet(self,magnet):
        h=debrid_identity.magnet_hash(magnet)
        result=await asyncio.to_thread(self._request,'v4/magnet/upload',{'magnets[]':[magnet]})
        return self._added(result,'magnets',h)

    async def add_torrent(self,data):
        h=debrid_identity.torrent_hash(data)
        boundary='tgarr'+secrets.token_hex(16)
        body=(('--'+boundary+'\r\nContent-Disposition: form-data; name="files[]"; filename="upload.torrent"\r\n'
              'Content-Type: application/x-bittorrent\r\n\r\n').encode()+data+('\r\n--'+boundary+'--\r\n').encode())
        result=await asyncio.to_thread(self._request,'v4/magnet/upload/file',None,body,'multipart/form-data; boundary='+boundary)
        return self._added(result,'files',h)

    async def torrents(self,offset=0,limit=100):
        # The documented status list does not guarantee hashes. Without one,
        # an ambiguous submission cannot safely be linked to a queued job.
        raise ProviderError(None)

    async def info(self,torrent_id,expected_hash=None):
        ident=_id(torrent_id)
        if not isinstance(expected_hash,str) or not _HASH.fullmatch(expected_hash): raise ValueError('invalid info hash')
        data=await asyncio.to_thread(self._request,'v4.1/magnet/status',{'id':ident})
        rows=data.get('magnets'); rows=[rows] if isinstance(rows,dict) else rows
        if not isinstance(rows,list) or len(rows)!=1 or not isinstance(rows[0],dict): raise ProviderError(None)
        row=rows[0]
        if _id(row.get('id'))!=ident: raise ProviderError(None)
        remote_hash=row.get('hash')
        if remote_hash is not None and str(remote_hash).lower()!=expected_hash: raise ProviderError(None)
        code=row.get('statusCode')
        if type(code) is not int or not 0<=code<=15: raise ProviderError(None)
        state='downloaded' if code==4 else 'downloading' if code<4 else 'error'
        files=[]; links=[]
        if state=='downloaded':
            tree=row.get('files')
            if tree is None:
                data=await asyncio.to_thread(self._request,'v4/magnet/files',{'id[]':[ident]})
                entries=data.get('magnets')
                if not isinstance(entries,list) or len(entries)!=1 or not isinstance(entries[0],dict) or _id(entries[0].get('id'))!=ident:
                    raise ProviderError(None)
                tree=entries[0].get('files')
            def visit(nodes,parts):
                if not isinstance(nodes,list) or len(parts)>63: raise ValueError('invalid provider files')
                for item in nodes:
                    if not isinstance(item,dict) or not isinstance(item.get('n'),str): raise ValueError('invalid provider files')
                    path=debrid_manifest.safe_path('/'+'/'.join(parts+[item['n']]))
                    if 'e' in item:
                        visit(item['e'],path.split('/'))
                    else:
                        size=item.get('s'); link=debrid_manifest.safe_link(item.get('l'))
                        if type(size) is not int or not 0<=size<2**63 or len(files)>=10_000: raise ValueError('invalid provider files')
                        files.append({'id':len(files)+1,'path':'/'+path,'bytes':size,'selected':1}); links.append(link)
            visit(tree,[])
        return {'id':ident,'hash':expected_hash,'status':state,'filename':row.get('filename'),'files':files,'links':links}

    async def unrestrict(self,link):
        debrid_manifest.safe_link(link)
        result=await asyncio.to_thread(self._request,'v4/link/unlock',{'link':link})
        if result.get('delayed'): raise ProviderError(None)
        url=result.get('link')
        # The API documents HTTP links. Try the equivalent HTTPS endpoint;
        # never send a generated private download link over cleartext.
        if isinstance(url,str) and url.startswith('http://'): url='https://'+url[7:]
        return {'download':debrid_manifest.safe_link(url),'filesize':result.get('filesize')}
