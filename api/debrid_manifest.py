"""Validate provider torrent metadata before it can reach the local disk."""
import ipaddress
import re
import unicodedata
from urllib.parse import urlsplit

_ID=re.compile(r'^[A-Za-z0-9_-]{1,384}$')
_HASH=re.compile(r'^[0-9a-f]{40}$')
_STATUS={'magnet_error','magnet_conversion','waiting_files_selection','queued','downloading',
         'downloaded','error','virus','compressing','uploading','dead'}


def safe_path(value):
    if not isinstance(value,str) or not value.startswith('/') or len(value)>2048 or '\\' in value:
        raise ValueError('invalid provider path')
    parts=value[1:].split('/')
    if not parts or len(parts)>64: raise ValueError('invalid provider path')
    out=[]
    for part in parts:
        part=unicodedata.normalize('NFC',part)
        if (not part or part in ('.','..') or len(part.encode('utf8'))>255
                or any(ord(c)<32 or ord(c)==127 for c in part)):
            raise ValueError('invalid provider path')
        out.append(part)
    return '/'.join(out)


def safe_link(value):
    if not isinstance(value,str) or len(value)>8192 or any(ord(c)<32 for c in value):
        raise ValueError('invalid provider link')
    p=urlsplit(value)
    if p.scheme!='https' or not p.hostname or p.username is not None or p.password is not None or p.fragment:
        raise ValueError('invalid provider link')
    try:
        if p.port not in (None,443): raise ValueError('invalid provider link')
        try: addr=ipaddress.ip_address(p.hostname)
        except ValueError: addr=None
        if addr is not None and not addr.is_global: raise ValueError('invalid provider link')
    except ValueError: raise ValueError('invalid provider link') from None
    return value


def parse_info(value,provider_id,info_hash):
    if (not isinstance(value,dict) or not isinstance(provider_id,str) or not _ID.fullmatch(provider_id)
        or not isinstance(info_hash,str) or not _HASH.fullmatch(info_hash)
        or value.get('id')!=provider_id or str(value.get('hash','')).lower()!=info_hash
        or value.get('status') not in _STATUS): raise ValueError('invalid provider metadata')
    files=value.get('files',[])
    links=value.get('links',[])
    if not isinstance(files,list) or len(files)>10_000 or not isinstance(links,list) or len(links)>10_000:
        raise ValueError('invalid provider metadata')
    result=[]; ids=set(); paths=set()
    for f in files:
        if not isinstance(f,dict): raise ValueError('invalid provider file')
        ident,size,selected=f.get('id'),f.get('bytes'),f.get('selected')
        if (type(ident) is not int or not 0<ident<2**31 or ident in ids or type(size) is not int
                or not 0<=size<2**63 or type(selected) is not int or selected not in (0,1)):
            raise ValueError('invalid provider file')
        path=safe_path(f.get('path')); key=path.casefold()
        if key in paths: raise ValueError('duplicate provider path')
        ids.add(ident); paths.add(key)
        result.append({'id':ident,'path':path,'size':size,'selected':bool(selected)})
    links=[safe_link(x) for x in links]
    if value['status']=='downloaded' and len(links)!=sum(f['selected'] for f in result):
        raise ValueError('provider files and links do not match')
    name=value.get('filename')
    if not isinstance(name,str) or not name.strip() or len(name)>500 or any(ord(c)<32 or ord(c)==127 for c in name):
        name=None
    # how far the provider itself has got, in percent, where it says so
    progress=value.get('progress')
    progress=float(progress) if type(progress) in (int,float) and 0<=progress<=100 else None
    # how large the provider says the whole download is, and whether it calls it stalled
    size=value.get('size')
    if type(size) is not int: size=value.get('bytes')
    size=size if type(size) is int and 0<size<2**63 else None
    return {'status':value['status'],'files':result,'links':links,'name':name,'progress':progress,
            'size':size,'stalled':value.get('stalled') is True}
