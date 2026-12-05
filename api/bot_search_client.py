"""Bounded on-demand central bot-resource search with mandatory revalidation."""
import copy
import json
import re
import threading
import urllib.error
import urllib.request
import zlib
from collections import OrderedDict

MAX_WIRE=128*1024
MAX_BODY=256*1024
MAX_CACHE=128
_NAME=re.compile(r'^[a-z][a-z0-9_]{0,31}$')
_START=re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_cache=OrderedDict()
_lock=threading.Lock()


def validate(page,after,limit):
    if not isinstance(page,dict) or page.get('status')!='ok' or not isinstance(page.get('items'),list) or len(page['items'])>limit:
        raise ValueError('invalid bot search response')
    last=after
    for item in page['items']:
        if not isinstance(item,dict): raise ValueError('invalid bot search result')
        rid,bot,start,title,audience=(item.get(k) for k in ('id','bot_id','start','title','audience'))
        locations=item.get('locations')
        if (type(rid) is not int or not last<rid<2**63 or type(bot) is not int or not 0<bot<2**63
                or not isinstance(start,str) or not _START.fullmatch(start) or not isinstance(title,str)
                or not title.strip() or len(title)>300 or audience not in ('sfw','nsfw')
                or not isinstance(locations,list) or not 1<=len(locations)<=8):
            raise ValueError('invalid bot search result')
        last=rid
        seen=set()
        for loc in locations:
            if not isinstance(loc,dict): raise ValueError('invalid public location')
            chat,sender,msg=loc.get('chat_id'),loc.get('sender_id'),loc.get('message_id')
            chat_name,sender_name=loc.get('chat_username'),loc.get('sender_username')
            if (type(chat) is not int or not -(2**63)<chat<0 or type(sender) is not int or not 0<sender<2**63
                    or type(msg) is not int or not 0<msg<2**31 or not isinstance(chat_name,str)
                    or not _NAME.fullmatch(chat_name) or not isinstance(sender_name,str)
                    or not _NAME.fullmatch(sender_name) or (chat,sender,msg) in seen):
                raise ValueError('invalid public location')
            seen.add((chat,sender,msg))
    if type(page.get('next')) is not int or page['next']!=last:
        raise ValueError('invalid bot search cursor')
    return page


def search(base_url,query,after=0,limit=50):
    if (not isinstance(query,str) or not 2<=len(query.strip())<=100 or type(after) is not int
            or not 0<=after<2**63 or type(limit) is not int or not 1<=limit<=50):
        raise ValueError('invalid search')
    key=(base_url.rstrip('/'),query.strip(),after,limit)
    with _lock:
        cached=_cache.get(key)
        if cached: _cache.move_to_end(key)
    headers={'Content-Type':'application/json','Accept-Encoding':'gzip','User-Agent':'tgarr/bot-search'}
    if cached: headers['If-None-Match']=cached[0]
    raw=json.dumps({'query':key[1],'after':after,'limit':limit},ensure_ascii=False,separators=(',',':')).encode('utf-8')
    request=urllib.request.Request(key[0]+'/api/v1/bots/resources/search',data=raw,headers=headers,method='POST')
    try:
        with urllib.request.urlopen(request,timeout=5) as response:
            wire=response.read(MAX_WIRE+1)
            encoding=response.headers.get('content-encoding','').lower()
            etag=response.headers.get('etag','')
    except urllib.error.HTTPError as e:
        if e.code==304 and cached:
            return copy.deepcopy(cached[1])
        raise
    if len(wire)>MAX_WIRE: raise ValueError('bot search response too large')
    if encoding=='gzip':
        decoder=zlib.decompressobj(16+zlib.MAX_WBITS)
        wire=decoder.decompress(wire,MAX_BODY+1)
        if len(wire)>MAX_BODY or decoder.unconsumed_tail or decoder.unused_data or not decoder.eof:
            raise ValueError('invalid compressed bot search response')
    elif encoding:
        raise ValueError('unsupported bot search encoding')
    page=validate(json.loads(wire),after,limit)
    if etag and len(etag)<=128:
        with _lock:
            _cache[key]=(etag,copy.deepcopy(page))
            _cache.move_to_end(key)
            while len(_cache)>MAX_CACHE: _cache.popitem(last=False)
    return page
