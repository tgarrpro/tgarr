"""Budgeted, bounded background HTTP for the staged bot resource mirror.

No scheduler or product search calls this module yet. Snapshot tokens stay in
headers, redirects are rejected, and both request and response budgets reserve
before network I/O. Timeouts remain conservatively charged.
"""
import asyncio
import urllib.error
import urllib.parse
import urllib.request
import uuid

import bot_resource_mirror as mirror
import central_download_budget as download_budget
import central_response
import upload_budget

MAX_BOTS=10
MAX_ITEMS=20
MAX_WIRE=32*1024
MAX_BODY=64*1024
OVERHEAD=1024


class DownloadBudgetExhausted(Exception):pass
class Unsupported(Exception):pass
class FeedError(Exception):
    def __init__(self,status):
        self.status=status
        super().__init__('center resource feed returned HTTP '+str(status))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


class Transport:
    def __init__(self,pool,base_url,user_agent,instance,download_limit,upload_limit):
        parsed=urllib.parse.urlsplit(base_url)
        if (parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ('','/') or parsed.query or parsed.fragment
            or (parsed.scheme=='http' and parsed.hostname not in ('127.0.0.1','localhost','::1'))):
            raise ValueError('invalid center URL')
        if any(not isinstance(v,str) or not 1<=len(v)<=200 or not v.isascii() or '\r' in v or '\n' in v
               for v in (user_agent,instance)):
            raise ValueError('invalid transport identity')
        if (type(download_limit) is not int or not 0<=download_limit<=2**40 or
            type(upload_limit) is not int or not 0<=upload_limit<=2**40):raise ValueError('invalid transport budget')
        self.pool,self.base,self.user_agent,self.instance=pool,base_url.rstrip('/'),user_agent,instance
        self.download_limit,self.upload_limit=download_limit,upload_limit

    async def _request(self,path,params=None,token=None,method='GET'):
        query=urllib.parse.urlencode(params or {})
        url=self.base+path+('?' + query if query else '')
        headers={'User-Agent':self.user_agent,'Accept-Encoding':'gzip','X-Tgarr-Instance':self.instance}
        if token is not None:
            if not isinstance(token,uuid.UUID):raise ValueError('invalid snapshot token')
            headers['X-Tgarr-Snapshot']=str(token)
        amount=OVERHEAD+len(path.encode())+len(query.encode())+sum(len(k)+len(v) for k,v in headers.items())
        async with self.pool.acquire() as conn,conn.transaction():
            reservation=await download_budget.reserve(conn,self.download_limit)
            if reservation is None:raise DownloadBudgetExhausted()
            if not await upload_budget.reserve(conn,amount,self.upload_limit,'bot'):raise upload_budget.Exhausted()

        def send():
            req=urllib.request.Request(url,headers=headers,method=method)
            opener=urllib.request.build_opener(NoRedirect())
            try:
                with opener.open(req,timeout=20) as response:
                    if response.headers.get('content-encoding','').lower().strip()!='gzip':
                        raise ValueError('center response is not gzip')
                    document,wire=central_response.read_json(response,max_wire=MAX_WIRE,max_body=MAX_BODY,return_wire=True)
                    return response.status,document,wire
            except urllib.error.HTTPError as error:
                with error:
                    raw=error.read(MAX_WIRE+1)
                    if len(raw)>MAX_WIRE:raise ValueError('center error response too large')
                    return error.code,None,len(raw)

        status,document,wire=await asyncio.to_thread(send)
        try:
            async with self.pool.acquire() as conn:await download_budget.settle(conn,reservation,wire)
        except Exception:pass  # a failed settlement remains conservatively charged
        if status==404:raise Unsupported()
        if status!=200:raise FeedError(status)
        if not isinstance(document,dict) or document.get('status')!='ok':raise ValueError('invalid center response')
        return document

    async def capabilities(self):
        doc=await self._request('/api/v1/bots/resources/capabilities')
        if (doc.get('protocol')!='bot-resource-mirror-v1' or doc.get('max_bots')!=MAX_BOTS
            or doc.get('max_items')!=MAX_ITEMS or doc.get('max_wire')!=MAX_WIRE):
            raise Unsupported()
        return True

    async def delta(self,cursors):
        if not isinstance(cursors,list) or not 1<=len(cursors)<=MAX_BOTS:raise ValueError('invalid cursors')
        values=[];requested={}
        for pair in cursors:
            if not isinstance(pair,(tuple,list)) or len(pair)!=2:raise ValueError('invalid cursor')
            bot,after=pair
            if not mirror._id(bot) or not mirror._generation(after) or bot in requested:raise ValueError('invalid cursor')
            requested[bot]=after;values.append(str(bot)+':'+str(after))
        doc=await self._request('/api/v1/bots/resources/delta',{'c':','.join(values)})
        pages=doc.get('pages');more=doc.get('more')
        if not isinstance(pages,list) or len(pages)>len(cursors) or type(more) is not bool or more!=(len(pages)<len(cursors)):
            raise ValueError('invalid delta response')
        for index,page in enumerate(pages):
            if not isinstance(page,dict) or page.get('bot_id')!=cursors[index][0]:raise ValueError('invalid delta order')
            if page.get('reset') is True:
                if set(page)!={'bot_id','reset'}:raise ValueError('invalid reset')
            else:mirror.validate_page(page['bot_id'],requested[page['bot_id']],page)
        return pages,more

    async def start_snapshot(self,bot_id):
        if not mirror._id(bot_id):raise ValueError('invalid bot')
        doc=await self._request('/api/v1/bots/resources/snapshot/start',{'bot':bot_id})
        try:token=uuid.UUID(doc.get('token',''))
        except (ValueError,AttributeError):raise ValueError('invalid snapshot') from None
        if not mirror._generation(doc.get('anchor')):raise ValueError('invalid snapshot')
        return token,doc['anchor']

    async def snapshot_page(self,token,after):
        if not mirror._generation(after):raise ValueError('invalid snapshot cursor')
        return await self._request('/api/v1/bots/resources/snapshot/page',{'after':after},token)

    async def snapshot_ready(self,token,after):
        if not mirror._generation(after):raise ValueError('invalid snapshot cursor')
        doc=await self._request('/api/v1/bots/resources/snapshot/ready',{'after':after},token)
        if type(doc.get('ready')) is not bool or doc.get('cursor')!=after:raise ValueError('invalid barrier')
        return doc['ready']

    async def finish_snapshot(self,token):
        doc=await self._request('/api/v1/bots/resources/snapshot/finish',token=token,method='POST')
        if type(doc.get('finished')) is not bool:raise ValueError('invalid snapshot receipt')
        return doc['finished']
