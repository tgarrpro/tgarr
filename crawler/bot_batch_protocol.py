"""Client-side canonicalization for public-message index attestations.

Only caller-verified public origins belong here. Private bot replies, session
identifiers, file IDs and account IDs are not part of the wire payload.
"""
import hashlib
import json
import re

MAX_GROUP=50
_START=re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_BLOCKED=re.compile(r'\b(loli|lolicon|shota|shotacon|child\s*porn|kid\s*porn|'
 r'pre[\s_-]*teen|under[\s_-]*age|cp(?!125[0-8]\b)\d{3,}|cp_(?:young|teen|kid|pthc|lolita|child))\b',re.I)


def canonical(entries):
    if not isinstance(entries,(list,tuple)) or not 1<=len(entries)<=MAX_GROUP:raise ValueError('invalid batch')
    clean=[]
    for item in entries:
        if not isinstance(item,(tuple,list)) or len(item)!=6:raise ValueError('invalid entry')
        bot,start,chat,sender,msg,title=item
        if (type(bot) is not int or not 0<bot<2**63 or not isinstance(start,str) or not _START.fullmatch(start)
            or type(chat) is not int or not -(2**63)<chat<0 or type(sender) is not int or not 0<sender<2**63
            or type(msg) is not int or not 0<msg<2**31 or not isinstance(title,str) or not title.strip()
            or len(title)>300 or '\x00' in title or _BLOCKED.search(title)):
            raise ValueError('invalid public entry')
        title=title.strip()
        try:title.encode('utf-8')
        except UnicodeError:raise ValueError('invalid title') from None
        clean.append((bot,start,chat,sender,msg,title))
    source=(clean[0][0],clean[0][2],clean[0][3],clean[0][4])
    if any((x[0],x[2],x[3],x[4])!=source for x in clean):raise ValueError('mixed public messages')
    rows=sorted(clean)
    if len({x[1] for x in rows})!=len(rows):raise ValueError('duplicate payload')
    digest=hashlib.sha256(json.dumps(rows,ensure_ascii=True,separators=(',',':')).encode('ascii')).hexdigest()
    return source,rows,digest


def wire(entries):
    source,rows,digest=canonical(entries)
    payload=[dict(zip(('bot_id','start','chat_id','sender_id','message_id','title'),row)) for row in rows]
    return source,digest,payload
