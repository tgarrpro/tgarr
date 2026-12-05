"""Local Debrid configuration; secrets are never returned from settings APIs."""
import hashlib
import re

TOKENS={'real-debrid':'debrid_token','alldebrid':'debrid_token_alldebrid',
        'premiumize':'debrid_token_premiumize','torbox':'debrid_token_torbox'}
SUPPORTED=('real-debrid','alldebrid','torbox','premiumize')
ENABLE={name:'debrid_use_'+name.replace('-','_') for name in TOKENS}
KEYS=('debrid_enabled','debrid_provider','debrid_username','debrid_password','debrid_multi_version',*TOKENS.values(),*ENABLE.values())


def binding(cfg):
    provider=cfg.get('provider'); token=cfg.get('token')
    if provider not in ('real-debrid','alldebrid','premiumize','torbox') or not isinstance(token,str) or not token:
        raise ValueError('invalid provider account')
    return provider,hashlib.sha256((provider+'\0'+token).encode()).hexdigest()


async def load(conn,provider_override=None):
    rows=await conn.fetch('SELECT key,value FROM config WHERE key=ANY($1::text[])',list(KEYS))
    values={row['key']:row['value'] for row in rows}
    provider=provider_override or values.get('debrid_provider','real-debrid')
    return {'enabled':values.get('debrid_enabled')=='1','provider':provider,
            'token':values.get(TOKENS.get(provider,''),'') or '','username':values.get('debrid_username',''),
            'password':values.get('debrid_password','')}


def public(cfg):
    return {'enabled':cfg['enabled'],'provider':cfg['provider'],'username':cfg['username'],
            'token_configured':bool(cfg['token']),'password_configured':bool(cfg['password'])}


async def load_all(conn):
    rows=await conn.fetch('SELECT key,value FROM config WHERE key=ANY($1::text[])',list(KEYS))
    values={row['key']:row['value'] for row in rows}
    migrated=values.get('debrid_multi_version')=='1'
    previous=values.get('debrid_provider','real-debrid')
    providers={}
    for name,key in TOKENS.items():
        enabled=(values.get(ENABLE[name])=='1' if migrated else
                 values.get('debrid_enabled')=='1' and previous==name)
        providers[name]={'enabled':enabled,'token':values.get(key) or ''}
    return {'username':values.get('debrid_username') or '', 'password':values.get('debrid_password') or '',
            'providers':providers}


def known(cfg):
    """Return locally configured accounts, including disabled ones."""
    if 'providers' not in cfg:
        if not cfg.get('token'): return []
        name,ident=binding(cfg)
        return [{'provider':name,'token':cfg['token'],'binding':(name,ident),'enabled':bool(cfg.get('enabled'))}]
    result=[]
    for name in SUPPORTED:
        account=cfg['providers'].get(name) or {}
        if account.get('token'):
            name,ident=binding({'provider':name,'token':account['token']})
            result.append({'provider':name,'token':account['token'],'binding':(name,ident),'enabled':bool(account.get('enabled'))})
    return result


def active(cfg):
    return [account for account in known(cfg) if account['enabled']]


def public_all(cfg):
    return {'username':cfg['username'],'password_configured':bool(cfg['password']),
            'providers':{name:{'enabled':entry['enabled'],'configured':bool(entry['token']),
                               'supported':name in SUPPORTED} for name,entry in cfg['providers'].items()}}


async def save_all(conn,body):
    if not isinstance(body,dict) or not isinstance(body.get('providers'),dict): raise ValueError('invalid configuration')
    desired=body['providers']
    if set(desired)!=set(TOKENS): raise ValueError('invalid providers')
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',825013746642)
        old=await load_all(conn)
        user=_value(body.get('username',old['username']),200).strip()
        password=_value(body.get('password',''),1024) or old['password']
        entries={'debrid_multi_version':'1','debrid_username':user,'debrid_password':password}
        accounts={}
        for name in TOKENS:
            item=desired[name]
            if not isinstance(item,dict) or type(item.get('enabled')) is not bool: raise ValueError('invalid provider')
            clear=item.get('clear',False)
            if type(clear) is not bool or (clear and item['enabled']): raise ValueError('invalid provider')
            if item['enabled'] and name not in SUPPORTED: raise ValueError('unsupported provider')
            token='' if clear else (_value(item.get('token',''),1024).strip() or old['providers'][name]['token'])
            entries[TOKENS[name]]=token; entries[ENABLE[name]]='1' if item['enabled'] else '0'
            accounts[name]={'enabled':item['enabled'],'token':token}
        cfg={'username':user,'password':password,'providers':accounts}
        if active(cfg) and not (user and password): raise ValueError('incomplete download client account')
        for key,value in entries.items():
            await conn.execute('''INSERT INTO config(key,value) VALUES($1,$2)
                ON CONFLICT(key) DO UPDATE SET value=$2,updated_at=now()''',key,value)
    return public_all(cfg)


def _value(value,maximum):
    if not isinstance(value,str) or len(value)>maximum or re.search(r'[\x00-\x1f\x7f]',value):
        raise ValueError('invalid configuration')
    return value


async def save(conn,body):
    if not isinstance(body,dict) or type(body.get('enabled')) is not bool: raise ValueError('invalid configuration')
    provider=body.get('provider','real-debrid')
    if provider not in ('real-debrid','alldebrid','torbox'): raise ValueError('unsupported provider')
    clear=body.get('clear_credentials',False)
    if type(clear) is not bool or (clear and body['enabled']): raise ValueError('invalid configuration')
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)',825013746642)
        old=await load(conn)
        user=_value(body.get('username',old['username']),200).strip()
        selected=await load(conn,provider)
        token='' if clear else (_value(body.get('token',''),1024) or selected['token'])
        password='' if clear else (_value(body.get('password',''),1024) or old['password'])
        if body['enabled'] and not (user and password and token): raise ValueError('incomplete configuration')
        entries={'debrid_enabled':'1' if body['enabled'] else '0','debrid_provider':provider,
                 'debrid_username':user,TOKENS[provider]:token,'debrid_password':password}
        for key,value in entries.items():
            await conn.execute('''INSERT INTO config(key,value) VALUES($1,$2)
                ON CONFLICT(key) DO UPDATE SET value=$2,updated_at=now()''',key,value)
    return public({'enabled':body['enabled'],'provider':provider,'username':user,'token':token,'password':password})
