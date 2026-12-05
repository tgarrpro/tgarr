"""Budgeted optional fetch of a registry snapshot bucket."""
import asyncio
import re
import urllib.error
import urllib.parse
import urllib.request
import central_download_budget as budget
import central_response

_DIGEST=re.compile(r'^[0-9a-f]{64}$')

def retry_seconds(value):
    try:seconds=int(value)
    except (TypeError,ValueError,OverflowError):seconds=3600
    return max(1,min(43200,seconds))

async def fetch(pool,base_url,user_agent,audience,prefix,digest,limit):
    if audience not in ('sfw','nsfw') or not re.fullmatch(r'[0-9a-f]{0,32}',prefix):raise ValueError('invalid request')
    if digest is not None and (not isinstance(digest,str) or not _DIGEST.fullmatch(digest)):raise ValueError('invalid digest')
    async with pool.acquire() as conn:
        token=await budget.reserve(conn,limit)
    if token is None:return 'budget',None
    def get():
        params=urllib.parse.urlencode({'audience':audience,'prefix':prefix})
        headers={'User-Agent':user_agent,'Accept':'application/json','Accept-Encoding':'gzip'}
        if digest:headers['If-None-Match']='"'+digest+'"'
        request=urllib.request.Request(base_url+'/api/v1/registry/snapshot-v1?'+params,headers=headers)
        try:
            with urllib.request.urlopen(request,timeout=30) as r:
                result,wire=central_response.read_json(r,max_wire=budget.MAX_WIRE,max_body=64*1024,return_wire=True)
                return 'ok',result,wire
        except urllib.error.HTTPError as e:
            try:
                if e.code==304 and digest and e.headers.get('ETag')=='"'+digest+'"':return 'unchanged',None,0
                body=e.read(budget.MAX_WIRE+1)
                if len(body)>budget.MAX_WIRE:raise ValueError('error body too large')
                if e.code in (429,503):
                    return 'backoff',retry_seconds(e.headers.get('Retry-After')),len(body)
                return ('unsupported' if e.code in (404,410) else 'error'),None,len(body)
            finally:
                e.close()
    try:
        status,result,wire=await asyncio.to_thread(get)
    except Exception:
        # Uncertain wire usage stays reserved; never erase local entries.
        return 'error',None
    try:
        async with pool.acquire() as conn:await budget.settle(conn,token,wire)
    except Exception:pass
    return status,result


async def probe(pool,base_url,user_agent,limit):
    """Discover support using one small legacy response, within the shared budget."""
    try:
        async with pool.acquire() as conn:token=await budget.reserve(conn,limit)
    except Exception:return 'error'
    if token is None:return 'budget'
    def get():
        url=base_url+'/api/v1/registry?audience=sfw&only_verified=1&limit=1'
        req=urllib.request.Request(url,headers={'User-Agent':user_agent,'Accept':'application/json','Accept-Encoding':'gzip'})
        with urllib.request.urlopen(req,timeout=30) as r:
            return central_response.read_json(r,max_wire=budget.MAX_WIRE,max_body=64*1024,return_wire=True)
    try:
        body,wire=await asyncio.to_thread(get)
        if not isinstance(body,dict) or not isinstance(body.get('channels'),list) or len(body['channels'])>4:
            return 'error'
    except Exception:return 'error'
    try:
        async with pool.acquire() as conn:await budget.settle(conn,token,wire)
    except Exception:pass
    return 'supported' if body.get('snapshot_v1') is True else 'unsupported'
