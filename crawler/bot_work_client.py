"""Budgeted, fail-closed client for public source work leases."""
import gzip
import json
import time
from dataclasses import dataclass
import upload_budget


@dataclass(frozen=True)
class Lease:
    job_id: int
    token: str
    expires: int


async def _post(pool, post, budget_limit, path, payload):
    charge = len(gzip.compress(json.dumps(payload).encode(),5))
    async with pool.acquire() as conn:
        if not await upload_budget.reserve(conn,charge,budget_limit,lane='bot'):
            raise upload_budget.Exhausted()
    result = await post(path,payload)
    if not isinstance(result,dict) or result.get('status') != 'ok':
        raise ValueError('invalid work response')
    return result


def _lease(value, now):
    if (not isinstance(value,dict) or type(value.get('job_id')) is not int
            or not 0 < value['job_id'] < 2**63 or not isinstance(value.get('token'),str)
            or not 20 <= len(value['token']) <= 100 or not value['token'].isascii()
            or type(value.get('expires')) is not int or not now < value['expires'] <= now+3600):
        raise ValueError('invalid work lease')
    return Lease(value['job_id'],value['token'],value['expires'])


async def claim(pool, post, budget_limit, uuid, bot, chat, sender):
    result = await _post(pool,post,budget_limit,'/api/v1/bots/work/claim',
                         {'instance_uuid':uuid,'bot_id':bot,'chat_id':chat,'sender_id':sender})
    if result.get('lease') is None:
        return None
    return _lease(result['lease'],time.time())


async def renew(pool, post, budget_limit, uuid, lease):
    result = await _post(pool,post,budget_limit,'/api/v1/bots/work/renew',
                         {'instance_uuid':uuid,'job_id':lease.job_id,'token':lease.token})
    if result.get('updated') is False:
        return None
    if result.get('updated') is not True:
        raise ValueError('invalid work renewal')
    return _lease({'job_id':lease.job_id,'token':lease.token,'expires':result.get('expires')},time.time())


async def release(pool, post, budget_limit, uuid, lease):
    result = await _post(pool,post,budget_limit,'/api/v1/bots/work/release',
                         {'instance_uuid':uuid,'job_id':lease.job_id,'token':lease.token})
    if type(result.get('updated')) is not bool:
        raise ValueError('invalid work release')
    return result['updated']


async def finish(pool, post, budget_limit, uuid, lease, outcome):
    if outcome not in ('complete','partial'):
        raise ValueError('invalid work outcome')
    result = await _post(pool,post,budget_limit,'/api/v1/bots/work/finish',
                         {'instance_uuid':uuid,'job_id':lease.job_id,'token':lease.token,'outcome':outcome})
    if type(result.get('updated')) is not bool:
        raise ValueError('invalid work completion')
    return result['updated']
