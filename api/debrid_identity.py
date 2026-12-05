"""Bounded torrent identity parsing for the local Debrid download adapter.

No network access, peer connections, seeding or logging. A torrent's v1 hash
is computed from the original bencoded info bytes, never a re-encoding.
"""
import base64
import binascii
import hashlib
import re
from urllib.parse import parse_qsl, urlsplit

MAX_TORRENT_BYTES=4_000_000
MAX_MAGNET_CHARS=16_384
_HEX=re.compile(r'^[0-9a-fA-F]{40}$')
_B32=re.compile(r'^[A-Za-z2-7]{32}$')


def magnet_hash(value):
    if not isinstance(value,str) or len(value)>MAX_MAGNET_CHARS or any(ord(c)<32 for c in value):
        raise ValueError('invalid magnet')
    u=urlsplit(value)
    if u.scheme.lower()!='magnet' or u.netloc or u.path or u.fragment: raise ValueError('invalid magnet')
    hashes=set()
    for key,xt in parse_qsl(u.query,keep_blank_values=True,max_num_fields=128):
        if key.lower()!='xt' or not xt.lower().startswith('urn:btih:'): continue
        v=xt[9:]
        if _HEX.fullmatch(v): hashes.add(v.lower())
        elif _B32.fullmatch(v):
            try: hashes.add(base64.b32decode(v.upper(),casefold=True).hex())
            except (ValueError,binascii.Error): raise ValueError('invalid info hash') from None
        else: raise ValueError('invalid info hash')
    if len(hashes)!=1: raise ValueError('missing or conflicting info hash')
    return hashes.pop()


def torrent_hash(data):
    if not isinstance(data,bytes) or not 0<len(data)<=MAX_TORRENT_BYTES:
        raise ValueError('invalid torrent')
    length=len(data); tokens=0
    def parse(pos,depth):
        nonlocal tokens
        tokens+=1
        if depth>64 or tokens>200_000 or pos>=length: raise ValueError('invalid bencoding')
        t=data[pos]
        if t==105:  # integer
            end=data.find(b'e',pos+1)
            if end<0: raise ValueError('invalid integer')
            raw=data[pos+1:end]
            if not re.fullmatch(rb'(?:0|-[1-9][0-9]*|[1-9][0-9]*)',raw) or len(raw)>20:
                raise ValueError('invalid integer')
            return int(raw),end+1
        if t in (108,100):
            result=[] if t==108 else {}; pos+=1
            while pos<length and data[pos]!=101:
                if t==108:
                    item,pos=parse(pos,depth+1); result.append(item)
                else:
                    key,pos=parse(pos,depth+1)
                    if not isinstance(key,bytes) or key in result: raise ValueError('invalid dictionary key')
                    value,pos=parse(pos,depth+1); result[key]=value
            if pos>=length: raise ValueError('unterminated container')
            return result,pos+1
        if 48<=t<=57:
            colon=data.find(b':',pos)
            if colon<0: raise ValueError('invalid string')
            raw=data[pos:colon]
            if not re.fullmatch(rb'(?:0|[1-9][0-9]*)',raw) or len(raw)>8: raise ValueError('invalid string length')
            end=colon+1+int(raw)
            if end>length: raise ValueError('truncated string')
            return data[colon+1:end],end
        raise ValueError('invalid bencoding')
    if data[:1]!=b'd': raise ValueError('invalid torrent root')
    pos=1; seen=set(); info=None; info_bytes=None
    while pos<length and data[pos]!=101:
        key,pos=parse(pos,1)
        if not isinstance(key,bytes) or key in seen: raise ValueError('invalid torrent key')
        seen.add(key); start=pos
        value,pos=parse(pos,1)
        if key==b'info': info=value; info_bytes=data[start:pos]
    if pos!=length-1 or data[pos:pos+1]!=b'e' or not isinstance(info,dict): raise ValueError('invalid torrent root')
    if (not isinstance(info.get(b'name'),bytes) or not info[b'name']
        or type(info.get(b'piece length')) is not int or info[b'piece length']<=0
        or not isinstance(info.get(b'pieces'),bytes) or len(info[b'pieces'])%20):
        raise ValueError('unsupported or invalid v1 torrent')
    return hashlib.sha1(info_bytes).hexdigest()
