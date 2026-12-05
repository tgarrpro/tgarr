"""Premiumize cloud transfers confined to a dedicated per-job folder."""
import asyncio
import base64
import json
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
import debrid_identity
import debrid_manifest
from debrid_real import ProviderError,_NoRedirect

BASE='https://www.premiumize.me/api/'
_ID=re.compile(r'^[A-Za-z0-9_-]{1,96}$')
_HASH=re.compile(r'^[0-9a-f]{40}$')


def _id(value):
    if not isinstance(value,str) or not _ID.fullmatch(value): raise ValueError('invalid provider ID')
    return value


def _pack(folder,transfer):
    value=json.dumps([_id(folder),_id(transfer)],separators=(',',':')).encode()
    return base64.urlsafe_b64encode(value).decode().rstrip('=')


def _unpack(value):
    if not isinstance(value,str) or not re.fullmatch('[A-Za-z0-9_-]{1,384}',value): raise ValueError('invalid provider ID')
    try:
        pair=json.loads(base64.urlsafe_b64decode(value+'='*((-len(value))%4)))
        if not isinstance(pair,list) or len(pair)!=2: raise ValueError()
        return _id(pair[0]),_id(pair[1])
    except (ValueError,TypeError,UnicodeError): raise ValueError('invalid provider ID') from None


class Premiumize:
    poll_delay=300
    def __init__(self,token,opener=None):
        if not isinstance(token,str) or not token or len(token)>1024 or any(ord(c)<32 for c in token):
            raise ValueError('invalid provider credential')
        self._token=token
        self._open=opener or urllib.request.build_opener(_NoRedirect()).open

    def _request(self,method,path,params=None,form=None,data=None,content_type=None):
        url=BASE+path
        if params: url+='?'+urllib.parse.urlencode(params)
        if form is not None:
            data=urllib.parse.urlencode(form).encode(); content_type='application/x-www-form-urlencoded'
        headers={'Authorization':'Bearer '+self._token,'Accept':'application/json'}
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
        except (urllib.error.URLError,TimeoutError,OSError,ValueError,UnicodeError): raise ProviderError(None) from None
        if not isinstance(payload,dict): raise ProviderError(None)
        if payload.get('status')!='success':
            code=payload.get('code')
            if code=='authentication_failed': status=401
            elif code=='permission_denied': status=403
            elif code=='rate_limit_reached': status=429
            elif code in ('service_unsupported','invalid_request','service_limit_reached','account_limit_reached'): status=400
            else: status=None
            raise ProviderError(status,code)
        return payload

    def _folder(self,info_hash):
        name='tgarr-'+info_hash[:12]+'-'+secrets.token_hex(8)
        return _id(self._request('POST','folder/create',form={'name':name}).get('id'))

    async def add_magnet(self,magnet):
        h=debrid_identity.magnet_hash(magnet)
        def add():
            folder=self._folder(h)
            result=self._request('POST','transfer/create',form={'src':magnet,'folder_id':folder})
            return _pack(folder,_id(result.get('id')))
        return await asyncio.to_thread(add)

    async def add_torrent(self,value):
        h=debrid_identity.torrent_hash(value)
        def add():
            folder=self._folder(h); boundary='tgarr'+secrets.token_hex(16)
            body=(('--'+boundary+'\r\nContent-Disposition: form-data; name="folder_id"\r\n\r\n'+folder+'\r\n'
                   '--'+boundary+'\r\nContent-Disposition: form-data; name="src"; filename="upload.torrent"\r\n'
                   'Content-Type: application/x-bittorrent\r\n\r\n').encode()+value+('\r\n--'+boundary+'--\r\n').encode())
            result=self._request('POST','transfer/create',data=body,content_type='multipart/form-data; boundary='+boundary)
            return _pack(folder,_id(result.get('id')))
        return await asyncio.to_thread(add)

    async def torrents(self,offset=0,limit=100):
        # Transfer listing has no documented info hash: never guess whether an
        # uncertain submission created a matching transfer.
        raise ProviderError(None)

    def _info(self,composite,expected_hash):
        folder,transfer=_unpack(composite)
        data=self._request('GET','transfer/list')
        rows=data.get('transfers')
        if not isinstance(rows,list) or len(rows)>10_000: raise ProviderError(None)
        found=[row for row in rows if isinstance(row,dict) and row.get('id')==transfer]
        if len(found)!=1: raise ProviderError(None)
        row=found[0]; status=row.get('status')
        if status not in ('queued','running','finished','seeding','error'): raise ProviderError(None)
        state='downloaded' if status in ('finished','seeding') else 'error' if status=='error' else 'downloading'
        files=[]; links=[]; seen=set(); visited=0
        def visit(folder_id,parts):
            nonlocal visited
            if folder_id in seen or len(parts)>63 or len(seen)>=1000: raise ValueError('invalid provider folders')
            seen.add(folder_id)
            result=self._request('GET','folder/list',params={'id':folder_id})
            if result.get('folder_id')!=folder_id or not isinstance(result.get('content'),list): raise ProviderError(None)
            for item in result['content']:
                visited+=1
                if visited>10_000 or not isinstance(item,dict): raise ValueError('invalid provider files')
                ident=_id(item.get('id')); name=item.get('name')
                if not isinstance(name,str): raise ValueError('invalid provider files')
                path=debrid_manifest.safe_path('/'+'/'.join(parts+[name]))
                if item.get('type')=='folder': visit(ident,path.split('/'))
                elif item.get('type')=='file':
                    size=item.get('size')
                    if type(size) is not int or not 0<=size<2**63: raise ValueError('invalid provider files')
                    files.append({'id':len(files)+1,'path':'/'+path,'bytes':size,'selected':1})
                    links.append('https://www.premiumize.me/_tgarr/'+folder_id+'/'+ident+'/'+str(size))
                else: raise ValueError('invalid provider files')
        if state=='downloaded': visit(folder,[])
        return {'id':composite,'hash':expected_hash,'status':state,'filename':row.get('name'),'files':files,'links':links}

    async def info(self,provider_id,expected_hash=None):
        if not isinstance(expected_hash,str) or not _HASH.fullmatch(expected_hash): raise ValueError('invalid hash')
        return await asyncio.to_thread(self._info,provider_id,expected_hash)

    async def unrestrict(self,link):
        parsed=urllib.parse.urlsplit(debrid_manifest.safe_link(link))
        match=re.fullmatch(r'/_tgarr/([A-Za-z0-9_-]{1,96})/([A-Za-z0-9_-]{1,96})/(0|[1-9][0-9]{0,18})',parsed.path)
        if parsed.hostname!='www.premiumize.me' or parsed.query or not match: raise ValueError('invalid file reference')
        folder,ident,size=match.groups()
        if int(size)>=2**63: raise ValueError('invalid size')
        row=await asyncio.to_thread(self._request,'GET','item/details',{'id':ident})
        if row.get('id')!=ident or row.get('folder_id')!=folder or row.get('size')!=int(size): raise ProviderError(None)
        return {'download':debrid_manifest.safe_link(row.get('link')),'filesize':int(size)}
