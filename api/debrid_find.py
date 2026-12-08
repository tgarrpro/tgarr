"""Looking for books and music in the household's own Jackett or Prowlarr.

tgarr knows no torrent site and keeps no index of them. Whoever runs Jackett or Prowlarr
gives its Torznab feed address and key here, as they would to Sonarr; a search is passed to
those feeds and what comes back is listed. Taking a result makes an ordinary Debrid job in a
shelf category (debrid_library), so a large pack still waits for its files to be chosen.
Only books and music: films and series are Sonarr's and Radarr's.
"""
import asyncio
import html
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import debrid_identity

# what is looked for -> (download-client category, Torznab categories)
KINDS={'books':('books','7000,8000'),'books-18':('books-18','7000,8000,6000'),'music':('music','3000')}
MAX_FEEDS=20
MAX_REPLY=16*1024*1024
# A feed over many sites fills its first hundred with whatever is popular on sites that found
# nothing; the two real answers of a small site came after them. Ask for many, list what fits.
ASK_FOR=1000
KEEP_SECONDS=1800
KEEP_RESULTS=3000
_ATTR='{http://torznab.com/schemas/2015/feed}attr'
_HASH=re.compile(r'^[0-9a-fA-F]{40}$')
_found={}                      # token -> (kept until, result); never leaves this process


def clean_feeds(text):
    """The feed addresses, one per line, as Jackett and Prowlarr show them."""
    feeds=[]
    for line in (text or '').splitlines():
        line=line.strip()
        if not line: continue
        url=urllib.parse.urlsplit(line)
        if url.scheme not in ('http','https') or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('invalid feed address')
        path=url.path.rstrip('/')
        if path.endswith('/api'): path=path[:-4]
        feed=urllib.parse.urlunsplit((url.scheme,url.netloc,path,'',''))
        if len(feed)>500: raise ValueError('invalid feed address')
        if feed not in feeds: feeds.append(feed)
    if len(feeds)>MAX_FEEDS: raise ValueError('too many feeds')
    return feeds


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None


def _get(url,limit=MAX_REPLY,timeout=45):
    """(status, where it points, body). A redirect is reported, not followed."""
    opener=urllib.request.build_opener(_NoRedirect)
    request=urllib.request.Request(url,headers={'User-Agent':'tgarr','Accept':'*/*'})
    try:
        with opener.open(request,timeout=timeout) as reply:
            body=reply.read(limit+1)
            if len(body)>limit: raise ValueError('reply too large')
            return reply.status,None,body
    except urllib.error.HTTPError as error:
        if error.code in (301,302,303,307,308): return error.code,error.headers.get('Location'),b''
        raise


def parse(body,feed):
    """The results of one Torznab reply. A result with nothing to fetch it by is left out."""
    if b'<!DOCTYPE' in body[:2048] or b'<!ENTITY' in body: raise ValueError('invalid feed reply')
    root=ET.fromstring(body)
    if root.tag=='error': raise ValueError('the feed refused: '+(root.get('description') or '')[:120])
    results=[]
    for item in root.iter('item'):
        attrs={a.get('name'):a.get('value') for a in item.iter(_ATTR)}
        # some sites escape their titles twice
        title=html.unescape((item.findtext('title') or '').strip())[:500]
        link=(item.findtext('link') or '').strip()
        enclosure=item.find('enclosure')
        if not link and enclosure is not None: link=(enclosure.get('url') or '').strip()
        magnet=attrs.get('magneturl') or (link if link.startswith('magnet:') else None)
        info_hash=(attrs.get('infohash') or '').lower()
        if magnet:
            try: info_hash=debrid_identity.magnet_hash(magnet)
            except ValueError: magnet=None
        if not magnet and _HASH.fullmatch(info_hash): magnet='magnet:?xt=urn:btih:'+info_hash
        if not _HASH.fullmatch(info_hash or ''): info_hash=None
        if not title or not (magnet or link.startswith(('http://','https://'))): continue
        def number(value):
            try: return max(0,int(float(value)))
            except (TypeError,ValueError): return None
        size=number(attrs.get('size') or item.findtext('size') or (enclosure.get('length') if enclosure is not None else None))
        results.append({'title':title,'size':size,'seeders':number(attrs.get('seeders')),'hash':info_hash,
                        'magnet':magnet,'link':None if magnet else link,'feed':feed,
                        'indexer':(item.findtext('jackettindexer') or item.findtext('prowlarrindexer') or '').strip()[:80]})
    return results


_ALL=re.compile(r'^(?P<base>.+/indexers)/all(?P<tail>/results/torznab)$')
_sites={}                      # an all-sites feed -> (known until, its sites' own feeds)
_threads=None


def _run(function,*args):
    """Sites are asked side by side, on threads of their own: a slow site holds nothing else up."""
    global _threads
    if _threads is None:
        import concurrent.futures
        _threads=concurrent.futures.ThreadPoolExecutor(max_workers=24,thread_name_prefix='find')
    return asyncio.get_running_loop().run_in_executor(_threads,function,*args)


async def sites(feeds,key,get=_get):
    """[(name, feed)] to ask one by one. Jackett's feed over all its sites is asked which sites it has."""
    out=[]
    for feed in feeds:
        match=_ALL.match(feed)
        if not match: out.append((urllib.parse.urlsplit(feed).netloc,feed)); continue
        known=_sites.get(feed)
        if not known or known[0]<time.monotonic():
            try:
                status,_,body=await _run(get,feed+'/api?'+urllib.parse.urlencode({'t':'indexers','configured':'true','apikey':key or ''}),MAX_REPLY,20)
                if status!=200 or b'<!DOCTYPE' in body[:2048] or b'<!ENTITY' in body: raise ValueError('no list')
                ids=[(x.get('id') or '',(x.findtext('title') or x.get('id') or '')[:80]) for x in ET.fromstring(body).iter('indexer')]
                each=[(name,match.group('base')+'/'+urllib.parse.quote(ident,safe='')+match.group('tail'))
                      for ident,name in ids if re.fullmatch(r'[A-Za-z0-9_.-]{1,80}',ident)]
                if not each: raise ValueError('no sites')
                known=(time.monotonic()+600,each); _sites[feed]=known
            except Exception:
                known=(0,[(urllib.parse.urlsplit(feed).netloc,feed)])        # asked as one, as before
        out.extend(known[1])
    return out[:200]


def _keep(results,kind):
    now=time.monotonic()
    for token in [t for t,(until,_) in _found.items() if until<now]: _found.pop(token,None)
    while len(_found)+len(results)>KEEP_RESULTS and _found: _found.pop(next(iter(_found)))
    for result in results:
        result['kind']=kind; result['token']=secrets.token_urlsafe(18)
        _found[result['token']]=(now+KEEP_SECONDS,result)


async def search_each(feeds,key,kind,query,get=_get,patience=30):
    """As each site answers: (its name, how many have answered, how many are asked, its new results or None if it failed).

    Only what is named for the search is listed: a site that finds nothing may answer with
    whatever is popular. The same torrent from a second site is not listed again."""
    if kind not in KINDS: raise ValueError('invalid kind')
    query=' '.join((query or '').split())
    if not 2<=len(query)<=200: raise ValueError('invalid query')
    words=query.casefold().split(); seen=set()
    asked=await sites(feeds,key,get)
    async def one(name,feed):
        url=feed+'/api?'+urllib.parse.urlencode({'t':'search','q':query,'cat':KINDS[kind][1],'limit':str(ASK_FOR),'apikey':key or ''})
        try:
            status,_,body=await asyncio.wait_for(_run(get,url,MAX_REPLY,patience),timeout=patience+5)
            if status!=200: raise ValueError('no answer')
            return name,parse(body,feed)
        except Exception:
            return name,None
    done=0
    for answer in asyncio.as_completed([one(name,feed) for name,feed in asked]):
        name,results=await answer; done+=1
        new=None
        if results is not None:
            new=[]
            for result in results:
                mark=result['hash'] or result['link']; title=result['title'].casefold()
                if mark in seen or not all(word in title for word in words): continue
                seen.add(mark); result['indexer']=result['indexer'] or name; new.append(result)
            new.sort(key=lambda r:(-(r['seeders'] or 0),r['title']))
            new=new[:200]; _keep(new,kind)
        yield name,done,len(asked),new


async def search(feeds,key,kind,query,get=_get):
    """(every site's results with the most shared first, sites that did not answer)."""
    results=[];failed=0
    async for _,_,_,new in search_each(feeds,key,kind,query,get):
        if new is None: failed+=1
        else: results.extend(new)
    results.sort(key=lambda r:(-(r['seeders'] or 0),r['title']))
    return results[:400],failed


def found(token):
    """A result of a recent search, by its token. Only what a search listed can be taken."""
    entry=_found.get(token) if isinstance(token,str) else None
    return entry[1] if entry and entry[0]>=time.monotonic() else None


async def source(result,get=_get):
    """What the Debrid job is made from: {'magnet':...} or {'torrent': bytes}."""
    if result['magnet']: return {'magnet':result['magnet']}
    link=result['link']
    here=urllib.parse.urlsplit(result['feed']); there=urllib.parse.urlsplit(link)
    if (there.scheme,there.netloc)!=(here.scheme,here.netloc): raise ValueError('the result is not served by the feed')
    status,location,body=await _run(get,link,debrid_identity.MAX_TORRENT_BYTES)
    if location is not None:
        if not location.startswith('magnet:'): raise ValueError('the result leads elsewhere')
        debrid_identity.magnet_hash(location); return {'magnet':location}
    if status!=200: raise ValueError('no answer')
    debrid_identity.torrent_hash(body); return {'torrent':body}
