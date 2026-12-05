"""Authenticated, expiring proof of a previously issued Usenet work lease."""
import base64,hashlib,hmac,json,time
MAX_AGE=90*86400

def _encode(data):return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')
def _decode(text):return base64.urlsafe_b64decode(text+'='*((-len(text))%4))
def issue(secret,window,instance,provider,now=None):
    if not isinstance(secret,str) or len(secret)<32:raise ValueError('missing grant secret')
    if type(window) is not int or not 0<window<2**63 or not isinstance(instance,str) or not instance or not isinstance(provider,str) or not provider:
        raise ValueError('invalid lease identity')
    now=int(time.time() if now is None else now)
    body=_encode(json.dumps({'w':window,'i':instance,'p':provider,'e':now+MAX_AGE},sort_keys=True,separators=(',',':')).encode())
    mac=_encode(hmac.new(secret.encode(),body.encode(),hashlib.sha256).digest())
    return body+'.'+mac

def verify(secret,token,window,instance,provider,now=None,allow_expired=False):
    if not isinstance(secret,str) or len(secret)<32 or not isinstance(token,str) or len(token)>1024:return False
    try:
        body,mac=token.split('.')
        expected=_encode(hmac.new(secret.encode(),body.encode(),hashlib.sha256).digest())
        if not hmac.compare_digest(mac,expected):return False
        payload=json.loads(_decode(body))
        now=int(time.time() if now is None else now)
        return (type(payload.get('w')) is int and payload['w']==window and payload.get('i')==instance
                and payload.get('p')==provider and type(payload.get('e')) is int and payload['e']>0
                and (allow_expired or now<payload['e']) and payload['e']<=now+MAX_AGE)
    except (ValueError,TypeError,KeyError,UnicodeError):return False

def renew(secret,token,window,instance,provider,now=None):
    now=int(time.time() if now is None else now)
    if not verify(secret,token,window,instance,provider,now=now,allow_expired=True):raise ValueError('invalid grant')
    return issue(secret,window,instance,provider,now=now)


def chunk_id(body):
    if not isinstance(body,dict):raise ValueError('invalid report')
    payload={k:v for k,v in body.items() if k not in ('chunk_id','lease_grant')}
    raw=json.dumps(payload,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode('ascii')
    return hashlib.sha256(raw).hexdigest()
