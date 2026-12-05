"""Exercise the actual worker with fake DB and HTTP, without importing main.py."""
import ast
import asyncio
import base64
import contextlib
import gzip
import json
import os
from pathlib import Path
import random
import time
import traceback
from types import SimpleNamespace
import unittest
import urllib.request
from unittest.mock import patch


class StopWorker(BaseException): pass


class Database:
    def __init__(self):
        self.used = 0
        self.marked = []
        self.deferred = []
        self.presence_retry = None
        self.scans = 0
        self.rows = [{'id': 1, 'tg_message_id': 7, 'file_unique_id': 'unique123456', 'file_name': 'a.mkv',
                      'file_size': 100, 'mime_type': 'video/x', 'media_type': 'video',
                      'audio_duration_sec': None, 'posted_at': None, 'channel_username': 'publicchan'}]

    def acquire(self): return self
    def transaction(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def execute(self, sql, *args):
        if "INSERT INTO config(key,value) VALUES('resource_presence_retry_after'" in sql:
            self.presence_retry = args[0]
        if "DELETE FROM config WHERE key='resource_presence_retry_after'" in sql:
            self.presence_retry = None
        if 'UPDATE messages SET contributed_at' in sql:
            self.marked.extend(args[0])
        if 'INSERT INTO federation_resource_rejections' in sql:
            self.deferred.extend(args[0])
        return 'OK'
    async def fetchrow(self, sql, *args):
        return {'reserved_bytes':self.used,'bot_reserved_bytes':0}
    async def fetch(self, sql, *args):
        self.scans += 1
        return self.rows
    async def executemany(self, sql, values):
        if 'UPDATE messages m SET contributed_at' in sql:
            self.marked.extend(row[0] for row in values)
        else: raise AssertionError(sql)
    async def fetchval(self, sql, *args):
        if "key='instance_uuid'" in sql: return 'instance'
        if "key='resource_presence_retry_after'" in sql: return self.presence_retry
        if 'SELECT reserved_bytes' in sql: return self.used or None
        if 'INSERT INTO federation_upload_budget' in sql:
            amount, limit, is_bot, ceiling = args
            if self.used + amount > min(limit,ceiling): return None
            self.used += amount
            return self.used
        if 'SELECT count(*)' in sql: return 0
        raise AssertionError(sql)


class Response:
    headers = {}
    def __init__(self, payload): self.payload = payload
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self, n=-1): return json.dumps(self.payload).encode()[:n]


class Logger:
    def __getattr__(self, name):
        if name == 'exception':
            return lambda *args, **kwargs: traceback.print_exc()
        if name in ('exception', 'error', 'warning'):
            return lambda *args, **kwargs: print('worker', name, *args)
        return lambda *args, **kwargs: None


def load_worker(db, sleeps, presence_post=None):
    tree = ast.parse(Path(__file__).with_name('main.py').read_text(encoding='utf-8'))
    func = next(x for x in tree.body if isinstance(x, ast.AsyncFunctionDef) and x.name == 'contribute_resources_worker')
    helper = next(x for x in tree.body if isinstance(x, ast.AsyncFunctionDef) and x.name == '_record_confirmed_resources')
    module = ast.Module(body=[helper, func], type_ignores=[])
    async def heartbeat(*args, **kwargs): pass
    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 1: raise StopWorker()
    fake_async = SimpleNamespace(sleep=sleep, to_thread=asyncio.to_thread)
    ns = dict(CONTRIBUTE_RESOURCES_ENABLED=True, CONTRIBUTE_RESOURCES_BATCH=5000,
              CONTRIBUTE_RESOURCES_INTERVAL_SEC=10, _presence_retry=[0 if presence_post else float('inf')],
              _heartbeat=heartbeat, _adaptive_sleep_seconds=lambda n: 10,
              db_pool=db, asyncio=fake_async, log=Logger(), random=random, time=time,
              os=os, json=json, gzip=gzip, urllib=__import__('urllib'),
              REGISTRY_URL='https://example.invalid', TGARR_UA='tgarr/test', TGARR_VERSION='0.5.20',
              _central_post=presence_post)
    exec(compile(module, str(Path(__file__).with_name('main.py')), 'exec'), ns)
    return ns['contribute_resources_worker']


class Worker(unittest.IsolatedAsyncioTestCase):
    async def run_case(self, response, limit):
        db, sleeps, requests = Database(), [], []
        def send(req, timeout):
            requests.append(req)
            return Response(response)
        with patch.dict(os.environ, {'TGARR_BACKGROUND_UPLOAD_DAILY_BYTES': str(limit)}), \
             patch('urllib.request.urlopen', side_effect=send):
            worker = load_worker(db, sleeps)
            with self.assertRaises(StopWorker):
                await worker()
        return db, requests

    async def test_accepted_batch_is_charged_and_acknowledged(self):
        db, requests = await self.run_case({'status':'ok', 'accepted':1, 'rejected':0}, 10000)
        self.assertEqual(db.marked, [1])
        self.assertEqual(len(requests), 1)
        self.assertEqual(db.used, len(requests[0].data))

    async def test_partial_acceptance_does_not_acknowledge_rejected_rows(self):
        db, requests = await self.run_case({'status':'ok', 'accepted':0, 'rejected':1}, 10000)
        self.assertEqual(db.marked, [])
        self.assertEqual(db.deferred, [])
        self.assertEqual(len(requests), 1)

    async def test_explicit_rejection_is_not_marked_as_delivered(self):
        db, requests = await self.run_case({'status':'ok', 'accepted':0, 'rejected':1,
                                            'accepted_bitmap_v1':'AA=='}, 10000)
        self.assertEqual(db.marked, [])
        self.assertEqual(db.deferred, [1])
        self.assertEqual(len(requests), 1)

    async def test_exhausted_budget_never_sends_or_acknowledges(self):
        db, requests = await self.run_case({'status':'ok', 'accepted':1, 'rejected':0}, 1)
        self.assertEqual(db.marked, [])
        self.assertEqual(requests, [])
        self.assertEqual(db.scans, 0)

    async def test_presence_request_is_bounded_and_uncharged_rows_remain(self):
        db, sleeps, probes, requests = Database(), [], [], []
        db.rows = [dict(db.rows[0], id=i, tg_message_id=i, file_unique_id=('unique%025d' % i)) for i in range(1, 1001)]
        async def presence(path, payload):
            probes.append(payload)
            n = len(payload['entries'])
            return {'status':'ok', 'version':1, 'count':n,
                    'present':base64.b64encode(bytes((n+7)//8)).decode()}
        def send(req, timeout):
            requests.append(req)
            count = len(json.loads(gzip.decompress(req.data))['resources'])
            return Response({'status':'ok','accepted':count,'rejected':0})
        with patch.dict(os.environ, {'TGARR_BACKGROUND_UPLOAD_DAILY_BYTES':'4096'}), patch('urllib.request.urlopen',side_effect=send):
            with self.assertRaises(StopWorker): await load_worker(db, sleeps, presence)()
        self.assertEqual(len(probes), 1)
        encoded = gzip.compress(json.dumps(probes[0]).encode(), 5)
        self.assertLessEqual(len(encoded), 1024)
        self.assertLess(len(probes[0]['entries']), len(db.rows))
        self.assertEqual(db.used, len(encoded) + len(requests[0].data))

    async def test_unavailable_presence_backoff_survives_restart(self):
        db, probes = Database(), []
        async def presence(path, payload):
            probes.append(payload)
            raise OSError('old centre')
        def send(req, timeout): return Response({'status':'ok','accepted':1,'rejected':0})
        with patch.dict(os.environ, {'TGARR_BACKGROUND_UPLOAD_DAILY_BYTES':'10000'}), patch('urllib.request.urlopen',side_effect=send):
            for _ in range(2):
                with self.assertRaises(StopWorker): await load_worker(db, [], presence)()
        self.assertEqual(len(probes), 1)
        self.assertGreater(int(db.presence_retry), int(time.time()))


if __name__ == '__main__': unittest.main()
