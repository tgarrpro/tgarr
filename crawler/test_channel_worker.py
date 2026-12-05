"""Exercise the real channel worker with fake PostgreSQL and HTTP."""
import ast
import asyncio
import gzip
import json
import os
from pathlib import Path
import random
import time
from types import SimpleNamespace
import unittest
import urllib.request
import uuid
from unittest.mock import patch


class Stop(BaseException): pass


class DB:
    def __init__(self, channels, seeds):
        self.channels, self.seeds = channels, seeds
        self.used, self.saved, self.marked, self.deferred, self.seed_deferred = 0, [], [], [], []
    def acquire(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def fetchrow(self, query, *args):
        if 'federation_upload_budget' in query: return {'reserved_bytes':self.used,'bot_reserved_bytes':0}
        return None
    async def fetch(self, query, *args):
        if 'FROM channels c' in query: return self.channels
        if 'FROM federation_channel_state' in query: return []
        if 'FROM seed_candidates' in query: return self.seeds
        raise AssertionError(query)
    async def fetchval(self, query, *args):
        if "key='channel_contribution_batch_size'" in query: return None
        if "key='seed_contribution_batch_size'" in query: return None
        if 'SELECT reserved_bytes' in query: return self.used or None
        if 'INSERT INTO federation_upload_budget' in query:
            amount, limit, is_bot, ceiling = args
            if self.used + amount > min(limit,ceiling): return None
            self.used += amount
            return self.used
        if 'SELECT count(*)' in query: return 0
        raise AssertionError(query)
    async def execute(self, query, *args):
        if 'UPDATE seed_candidates SET contributed_at' in query: self.marked.extend(args[0])
        if 'INSERT INTO federation_channel_state' in query: self.deferred.append(args[0])
        if 'INSERT INTO federation_seed_rejections' in query: self.seed_deferred.append(args[0])
        return 'OK'
    async def executemany(self, query, values): self.saved.extend(values)


class Response:
    headers = {}
    def __init__(self, data): self.data = data
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self): return json.dumps(self.data).encode()


class Logger:
    def __getattr__(self, name): return lambda *args, **kwargs: None


def worker(db):
    tree = ast.parse(Path(__file__).with_name('main.py').read_text(encoding='utf-8'))
    fn = next(x for x in tree.body if isinstance(x, ast.AsyncFunctionDef) and x.name == 'contribute_to_registry')
    sleeps = []
    async def sleep(n):
        sleeps.append(n)
        if len(sleeps) > 1: raise Stop()
    ns = dict(CONTRIBUTE_ENABLED=True, CONTRIBUTE_INTERVAL_SEC=100, CONTRIBUTE_MENTIONS_ENABLED=True,
              INSTANCE_UUID_ROTATE_DAYS=7, db_pool=db, os=os, time=time, random=random, uuidlib=uuid,
              asyncio=SimpleNamespace(sleep=sleep,to_thread=asyncio.to_thread),
              _adaptive_sleep_seconds=lambda n:10, REGISTRY_URL='https://example.invalid',
              TGARR_VERSION='0.5.20', TGARR_UA='test', json=json, gzip=gzip,
              urllib=__import__('urllib'), log=Logger())
    exec(compile(ast.Module(body=[fn],type_ignores=[]), 'worker', 'exec'), ns)
    return ns['contribute_to_registry']


class Worker(unittest.IsolatedAsyncioTestCase):
    async def run_worker(self, db, response, limit=10000):
        requests = []
        def send(req, timeout):
            requests.append(req)
            return Response(response)
        with patch.dict(os.environ, {'TGARR_BACKGROUND_UPLOAD_DAILY_BYTES':str(limit)}), patch('urllib.request.urlopen',side_effect=send):
            with self.assertRaises(Stop): await worker(db)()
        return requests

    async def test_acknowledged_channels_are_budgeted_and_saved(self):
        db = DB([{'username':'channel1','title':'Title','members_count':500,'media_count':100,'audience':'sfw'}], [])
        requests = await self.run_worker(db, {'status':'ok','accepted':1,'rejected':0})
        self.assertEqual(len(db.saved), 1)
        self.assertEqual(db.used, len(requests[0].data))
        self.assertEqual(len(json.loads(gzip.decompress(requests[0].data))['channels']), 1)

    async def test_seed_can_upload_without_channels(self):
        seed = {'username':'foundchan','invite_link':None,'source':'caption-mention','audience_hint':'sfw'}
        db = DB([], [seed])
        requests = await self.run_worker(db, {'status':'ok','accepted':0,'rejected':0,'seeds_accepted':1,'seeds_rejected':0})
        self.assertEqual(db.marked, ['foundchan'])
        self.assertEqual(len(requests), 1)

    async def test_exhausted_budget_leaves_channel_pending(self):
        db = DB([{'username':'channel1','title':'Title','members_count':500,'media_count':100,'audience':'sfw'}], [])
        self.assertEqual(await self.run_worker(db, {}, 1), [])
        self.assertEqual(db.saved, [])

    async def test_single_rejected_channel_is_deferred(self):
        db = DB([{'username':'channel1','title':'Title','members_count':500,'media_count':100,'audience':'sfw'}], [])
        await self.run_worker(db, {'status':'ok','accepted':0,'rejected':1})
        self.assertEqual(db.saved, [])
        self.assertEqual(db.deferred, ['channel1'])

    async def test_single_rejected_seed_is_deferred(self):
        seed = {'username':'badchan','invite_link':None,'source':'caption-mention','audience_hint':'sfw'}
        db = DB([], [seed])
        await self.run_worker(db, {'status':'ok','accepted':0,'rejected':0,
                                   'seeds_accepted':0,'seeds_rejected':1})
        self.assertEqual(db.marked, [])
        self.assertEqual(db.seed_deferred, ['badchan'])


if __name__ == '__main__': unittest.main()
