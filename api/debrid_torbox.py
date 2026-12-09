"""TorBox torrent API adapter, with seeding disabled on creation."""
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

BASE='https://api.torbox.app/v1/api/torrents/'
_ID=re.compile(r'^[1-9][0-9]{0,18}$')
_FILE=re.compile(r'^(?:0|[1-9][0-9]{0,18})$')
_HASH=re.compile(r'^[0-9a-f]{40}$')


def _id(value,allow_zero=False):
    if type(value) is int: value=str(value)
    if not isinstance(value,str) or not (_FILE if allow_zero else _ID).fullmatch(value):
        raise ValueError('invalid provider ID')
    return value


class TorBox:
    poll_delay=300

    def __init__(self,token,opener=None):
        if not isinstance(token,str) or not token or len(token)>1024 or any(ord(c)<32 for c in token):
            raise ValueError('invalid provider credential')
        self._token=token
        self._open=opener or urllib.request.build_opener(_NoRedirect()).open

    def _request(self,method,path,params=None,data=None,content_type=None):
        url=path if path.startswith('https://api.torbox.app/') else BASE+path
        if params: url+='?'+urllib.parse.urlencode(params)
        headers={'Authorization':'Bearer '+self._token,'Accept':'application/json','User-Agent':'tgarr/0.5.24'}
        if content_type: headers['Content-Type']=content_type
        req=urllib.request.Request(url,data=data,headers=headers,method=method)
        try:
            with self._open(req,timeout=20) as response:
                raw=response.read(2_000_001)
                if len(raw)>2_000_000: raise ProviderError(None)
                payload=json.loads(raw)
        except urllib.error.HTTPError as error:
            status=error.code; retry=error.headers.get('Retry-After') if error.headers else None
            error.close(); raise ProviderError(status,retry_after=retry) from None
        except (urllib.error.URLError,TimeoutError,OSError,ValueError,UnicodeError):
            raise ProviderError(None) from None
        if not isinstance(payload,dict): raise ProviderError(None)
        if payload.get('success') is not True:
            code=payload.get('error')
            # a refusal the provider states is not an uncertain add: its limits are waited out
            status=(429 if code in ('RATE_LIMIT_EXCEEDED','ACTIVE_LIMIT','COOLDOWN_LIMIT','MONTHLY_LIMIT') else
                    401 if code in ('UNAUTHORIZED','INVALID_TOKEN','NO_AUTH','BAD_TOKEN','AUTH_ERROR') else None)
            raise ProviderError(status,code)
        return payload.get('data')

    @staticmethod
    def _multipart(field,value,is_file=False):
        boundary='tgarr'+secrets.token_hex(16)
        def part(name,content,filename=None):
            disposition='Content-Disposition: form-data; name="'+name+'"'
            if filename: disposition+='; filename="'+filename+'"\r\nContent-Type: application/x-bittorrent'
            return ('--'+boundary+'\r\n'+disposition+'\r\n\r\n').encode()+content+b'\r\n'
        body=part('seed',b'3')+part('allow_zip',b'false')+part(field,value,'upload.torrent' if is_file else None)
        return body+('--'+boundary+'--\r\n').encode(),'multipart/form-data; boundary='+boundary

    @staticmethod
    def _added(data,expected_hash):
        if not isinstance(data,dict) or str(data.get('hash','')).lower()!=expected_hash:
            raise ProviderError(None)
        # With every download slot of the account in use TorBox accepts the torrent into its
        # queue: the answer names the hash but no torrent yet. It gets a number when it starts.
        if data.get('torrent_id') is None: raise ProviderError(None,'QUEUED')
        try: return _id(data.get('torrent_id'))
        except ValueError: raise ProviderError(None) from None

    async def add_magnet(self,magnet):
        h=debrid_identity.magnet_hash(magnet)
        body,ctype=self._multipart('magnet',magnet.encode())
        data=await asyncio.to_thread(self._request,'POST','createtorrent',None,body,ctype)
        return self._added(data,h)

    async def add_torrent(self,value):
        h=debrid_identity.torrent_hash(value)
        body,ctype=self._multipart('file',value,True)
        data=await asyncio.to_thread(self._request,'POST','createtorrent',None,body,ctype)
        return self._added(data,h)

    async def torrents(self,offset=0,limit=100):
        if type(offset) is not int or not 0<=offset<=100_000 or type(limit) is not int or not 1<=limit<=100:
            raise ValueError('invalid pagination')
        data=await asyncio.to_thread(self._request,'GET','mylist',{'offset':offset,'limit':limit,'bypass_cache':'true'})
        if not isinstance(data,list) or len(data)>limit: raise ProviderError(None)
        result=[]
        for row in data:
            if not isinstance(row,dict): raise ProviderError(None)
            try: ident=_id(row.get('id'))
            except ValueError: raise ProviderError(None) from None
            result.append({'id':ident,'hash':row.get('hash')})
        return result

    async def queued(self):
        """The hashes TorBox holds in its queue, waiting for a free download slot."""
        data=await asyncio.to_thread(self._request,'GET','https://api.torbox.app/v1/api/queued/getqueued',{'type':'torrent','bypass_cache':'true'})
        if data is None: return []
        if not isinstance(data,list) or len(data)>1000: raise ProviderError(None)
        result=[]
        for row in data:
            if not isinstance(row,dict): raise ProviderError(None)
            h=str(row.get('hash','')).lower()
            if _HASH.fullmatch(h): result.append(h)
        return result

    async def info(self,torrent_id,expected_hash=None):
        ident=_id(torrent_id)
        if not isinstance(expected_hash,str) or not _HASH.fullmatch(expected_hash): raise ValueError('invalid hash')
        row=await asyncio.to_thread(self._request,'GET','mylist',{'id':ident})
        if not isinstance(row,dict) or _id(row.get('id'))!=ident or str(row.get('hash','')).lower()!=expected_hash:
            raise ProviderError(None)
        if type(row.get('download_finished')) is not bool or type(row.get('download_present')) is not bool:
            raise ProviderError(None)
        finished=row['download_finished'] and row['download_present']
        files=[]; links=[]
        if finished:
            items=row.get('files')
            if not isinstance(items,list) or len(items)>10_000: raise ProviderError(None)
            for file in items:
                if not isinstance(file,dict): raise ProviderError(None)
                raw_id=_id(file.get('id'),True); size=file.get('size'); name=file.get('name')
                if type(size) is not int or not 0<=size<2**63 or not isinstance(name,str): raise ProviderError(None)
                path=debrid_manifest.safe_path('/'+name.lstrip('/'))
                files.append({'id':len(files)+1,'path':'/'+path,'bytes':size,'selected':1})
                links.append('https://api.torbox.app/_tgarr/'+ident+'/'+raw_id+'/'+str(size))
        progress=row.get('progress')                     # 0..1 of TorBox's own download
        progress=round(progress*100,3) if type(progress) in (int,float) and 0<=progress<=1 else None
        # "failed (processing)": TorBox got the whole torrent and then could not make its files. It says
        # so in words, stays like that, and keeps the download slot; it is not a download in progress.
        failed=not finished and str(row.get('download_state') or '').strip().lower().startswith('failed')
        return {'id':ident,'hash':expected_hash,'status':'downloaded' if finished else 'error' if failed else 'downloading',
                'filename':row.get('name'),'files':files,'links':links,'progress':progress,
                # what TorBox says the whole download weighs, and whether it calls it stalled
                'size':row.get('size'),'stalled':str(row.get('download_state') or '').lower().startswith('stalled')}

    async def remove(self,torrent_id):
        """Take the torrent off the account, giving its download slot back."""
        body=json.dumps({'torrent_id':int(_id(torrent_id)),'operation':'delete'}).encode()
        try:
            await asyncio.to_thread(self._request,'POST','controltorrent',None,body,'application/json')
        except ProviderError as error:
            if error.status!=404 and error.code!='ITEM_NOT_FOUND': raise      # already gone is gone

    async def unrestrict(self,link):
        parsed=urllib.parse.urlsplit(debrid_manifest.safe_link(link))
        match=re.fullmatch(r'/_tgarr/([1-9][0-9]{0,18})/(0|[1-9][0-9]{0,18})/(0|[1-9][0-9]{0,18})',parsed.path)
        if parsed.hostname!='api.torbox.app' or parsed.query or not match: raise ValueError('invalid provider file reference')
        ident,file_id,size=match.groups()
        if int(size)>=2**63: raise ValueError('invalid size')
        data=await asyncio.to_thread(self._request,'GET','requestdl',{'token':self._token,'torrent_id':ident,'file_id':file_id,'redirect':'false'})
        return {'download':debrid_manifest.safe_link(data),'filesize':int(size)}
