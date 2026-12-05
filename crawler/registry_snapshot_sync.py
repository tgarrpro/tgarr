"""Validate complete central directory snapshots before computing removals.

No network or database mutation is performed here. Callers must apply the
result atomically and only for a response authorized as a full directory view.
"""
import hashlib
import hmac
import json
import re

_NAME = re.compile(r'^[A-Za-z0-9_]{1,64}$')
_PREFIX = re.compile(r'^[0-9a-f]{0,32}$')
_DIGEST = re.compile(r'^[0-9a-f]{64}$')


def bucket_key(username):
    if not isinstance(username, str) or not _NAME.fullmatch(username):
        raise ValueError('invalid username')
    return hashlib.md5(username.lower().encode('ascii'), usedforsecurity=False).hexdigest()


def validate_bucket(response, prefix, audience, max_bytes=65536, max_rows=500):
    if not isinstance(prefix,str) or not _PREFIX.fullmatch(prefix) or audience not in ('sfw','nsfw'):
        raise ValueError('invalid request')
    if not isinstance(response,dict) or response.get('complete') is not True or response.get('split') is not False or response.get('prefix') != prefix:
        raise ValueError('incomplete bucket')
    rows=response.get('channels');digest=response.get('digest')
    if not isinstance(rows,list) or len(rows)>max_rows or not isinstance(digest,str) or not _DIGEST.fullmatch(digest):
        raise ValueError('invalid bucket')
    seen=set()
    for item in rows:
        if not isinstance(item,dict):raise ValueError('invalid row')
        name=item.get('username'); key=bucket_key(name); normalized=name.lower()
        if normalized in seen or not key.startswith(prefix) or item.get('audience') != audience:
            raise ValueError('inconsistent bucket')
        seen.add(normalized)
    ordered=sorted(rows,key=lambda item:(item['username'].lower(),item['username']))
    data=json.dumps(ordered,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf8')
    if len(data)>max_bytes or not hmac.compare_digest(hashlib.sha256(data).hexdigest(),digest):
        raise ValueError('bad bucket digest')
    return ordered


def absent_names(local_rows, validated_rows, prefix, audience):
    present={row['username'].lower() for row in validated_rows}
    result=[]
    for row in local_rows:
        if row.get('audience') != audience:continue
        name=row.get('username')
        if bucket_key(name).startswith(prefix) and name.lower() not in present:result.append(name)
    return result
