"""Talking to the registry about the Usenet index: taking a window of work, handing in cards,
searching. Plain HTTPS with the standard library; nothing here knows about NNTP.

What leaves this machine: the install's id (as for every other contribution), a short hash
of the news provider's domain (so that the registry can tell provider networks apart - never
the account), counts, hashes of posters, and cards: names and pointers.
"""
import gzip
import hashlib
import json
import urllib.parse
import urllib.request
import urllib.error
import central_response

# two-part public suffixes common among news providers; anything else: the last two labels
_TWO_PART = ("co.uk", "com.au", "co.nz", "co.za", "com.br")


def provider_key(host: str) -> str:
    """The same for every server name of one provider (news.example.com, eu.news.example.com,
    ssl-us.example.com): a hash of example.com."""
    h = (host or "").strip().lower().rstrip(".")
    labels = [x for x in h.split(".") if x]
    if not labels:
        return ""
    if labels[-1].isdigit():                       # an address, not a name: all of it
        dom = h
    else:
        n = 3 if ".".join(labels[-2:]) in _TWO_PART else 2
        dom = ".".join(labels[-n:])
    return hashlib.sha256(dom.encode()).hexdigest()[:16]


def _call(base: str, path: str, body=None, query=None, timeout: int = 60, sent=None) -> dict:
    url = base.rstrip("/") + path + ("?" + urllib.parse.urlencode(query) if query else "")
    headers = {"User-Agent": "tgarr/usenet-index", "Accept": "application/json", "Accept-Encoding": "gzip"}
    data = None
    if body is not None:
        data = gzip.compress(json.dumps(body, separators=(",", ":")).encode())
        headers.update({"Content-Type": "application/json", "Content-Encoding": "gzip"})
        if sent is not None:
            sent.append(len(data))                 # what goes out is counted before it leaves
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        result = central_response.read_json(r)
    if not isinstance(result,dict):
        raise ValueError("invalid registry response")
    return result


def capabilities(base: str):
    request=urllib.request.Request(base.rstrip('/')+'/api/v1/usenet/capabilities',headers={
        'User-Agent':'tgarr/usenet-index','Accept':'application/json','Accept-Encoding':'gzip'})
    try:
        with urllib.request.urlopen(request,timeout=15) as response:
            data,wire=central_response.read_json(response,max_wire=64*1024,max_body=64*1024,return_wire=True)
    except urllib.error.HTTPError as error:
        try:
            if error.code!=404:raise
            body=error.read(64*1024+1)
            if len(body)>64*1024:raise ValueError('capability response too large')
            return False,len(body)
        finally:error.close()
    if not isinstance(data,dict):raise ValueError('invalid capability response')
    return data.get('durable_reports') is True,wire


def pack_json(body: dict) -> bytes:
    return gzip.compress(json.dumps(body,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode('ascii'),mtime=0)


class RetryableStatus(Exception):
    def __init__(self,status,retry_after):
        self.status=status;self.retry_after=retry_after
        super().__init__('registry temporarily unavailable')


def _retry_after(value):
    try:seconds=int(value)
    except (TypeError,ValueError,OverflowError):seconds=3600
    return max(1,min(86400,seconds))


def post_wire(base: str,path: str,wire: bytes,timeout: int=180) -> dict:
    if not isinstance(wire,bytes) or not 0<len(wire)<=64*1024:
        raise ValueError('invalid compressed report')
    request=urllib.request.Request(base.rstrip('/')+path,data=wire,method='POST',headers={
        'User-Agent':'tgarr/usenet-index','Accept':'application/json','Accept-Encoding':'gzip',
        'Content-Type':'application/json','Content-Encoding':'gzip'})
    try:
        with urllib.request.urlopen(request,timeout=timeout) as response:
            result=central_response.read_json(response)
    except urllib.error.HTTPError as error:
        try:
            if error.code in (429,503):raise RetryableStatus(error.code,_retry_after((error.headers or {}).get('Retry-After'))) from None
            raise
        finally:error.close()
    if not isinstance(result,dict) or result.get('status')!='ok':
        raise RuntimeError('registry did not acknowledge the report')
    return result


def lease(base: str, instance_uuid: str, version: str, host: str, oldest=None, budget_articles: int = 0, groups=None,
          too_big=None) -> list:
    """Windows to read for the shared index: within budget_articles headers, in `groups` only (the ones this
    install reads for itself) - a registry from before 0.5.18 ignores both, and the install filters again.
    too_big: {window id: headers it would take} for windows this install holds and cannot read inside what it
    may spend. The registry takes them back and offers others; an older registry ignores this."""
    body = {"instance_uuid": instance_uuid, "tgarr_version": version, "provider_key": provider_key(host),
            "oldest": oldest, "budget_articles": budget_articles, "groups": list(groups or [])}
    if too_big:
        body["too_big"] = [{"id": int(k), "need": int(v)} for k, v in list(too_big.items())[-40:]]
    out = _call(base, "/api/v1/usenet/lease", body)
    return out.get("windows") or []


def pages(cards: list, size: int = 2000):
    """Cards in calls of `size`; always at least one call, so that a window with nothing in it
    is closed too."""
    if not cards:
        yield [], False
        return
    for i in range(0, len(cards), size):
        yield cards[i:i + size], i + size < len(cards)


def report(base: str, instance_uuid: str, version: str, host: str, window_id: int, stats: dict, posters: list,
           cards: list, empty: bool = False, sent=None) -> dict:
    """Hand in one window, in as many calls as it takes. Returns the totals the registry gave.
    `sent`, when given, is a list that receives the size of every request body."""
    total = {"accepted": 0, "refused": {}}
    first = True
    for chunk, more in pages(cards):
        out = _call(base, "/api/v1/usenet/report", {
            "instance_uuid": instance_uuid, "tgarr_version": version, "provider_key": provider_key(host),
            "window_id": window_id, "stats": stats if first else {}, "posters": posters if first else [],
            "cards": chunk, "more": more, "empty": empty and not cards}, timeout=180, sent=sent)
        if out.get("status") != "ok":
            raise RuntimeError(out.get("message") or "the registry did not take the report")
        total["accepted"] += out.get("accepted", 0)
        for k, v in (out.get("refused") or {}).items():
            total["refused"][k] = total["refused"].get(k, 0) + v
        first = False
    return total


def search(base: str, host: str, q: str, kind: str = "", limit: int = 100) -> list:
    out = _call(base, "/api/v1/usenet/search", query={"q": q or "", "kind": kind, "provider_key": provider_key(host),
                                                      "limit": limit, "audience": "any"}, timeout=20)
    return out.get("cards") or []
