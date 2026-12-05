"""Bound background seed discovery with the shared daily download budget."""
import asyncio,urllib.parse,urllib.request
import central_download_budget as budget
import central_response

async def fetch(pool,base_url,user_agent,batch,limit):
    if type(batch) is not int or not 1<=batch<=20:raise ValueError('invalid batch')
    async with pool.acquire() as conn:token=await budget.reserve(conn,limit)
    if token is None:return None
    def get():
        url=base_url.rstrip('/')+'/api/v1/seeds?'+urllib.parse.urlencode({'batch':batch,'kind':'invite'})
        req=urllib.request.Request(url,headers={'User-Agent':user_agent,'Accept-Encoding':'gzip'})
        with urllib.request.urlopen(req,timeout=30) as response:
            return central_response.read_json(response,max_wire=budget.MAX_WIRE,max_body=128*1024,return_wire=True)
    doc,wire=await asyncio.to_thread(get)
    try:
        async with pool.acquire() as conn:await budget.settle(conn,token,wire)
    except Exception:pass
    if not isinstance(doc,dict) or not isinstance(doc.get('seeds'),list) or len(doc['seeds'])>batch or any(not isinstance(x,dict) for x in doc['seeds']):
        raise ValueError('invalid seed response')
    return doc['seeds']
