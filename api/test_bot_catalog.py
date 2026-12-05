import unittest
from fastapi import FastAPI
import bot_catalog
from types import SimpleNamespace


class Client:
    def __init__(self, app): self.app = app
    async def post(self, path):
        sent = []
        scope = {'type':'http', 'asgi':{'version':'3.0'}, 'http_version':'1.1', 'method':'POST',
                 'scheme':'http', 'path':path, 'raw_path':path.encode(), 'query_string':b'',
                 'headers':[], 'client':('127.0.0.1', 1), 'server':('test', 80)}
        received = False
        async def receive():
            nonlocal received
            if received:
                return {'type':'http.disconnect'}
            received = True
            return {'type':'http.request', 'body':b'', 'more_body':False}
        async def send(message): sent.append(message)
        await self.app(scope, receive, send)
        start = next(m for m in sent if m['type'] == 'http.response.start')
        return SimpleNamespace(status_code=start['status'])
    async def aclose(self): pass


class DB:
    def __init__(self):
        self.choices = set()
    def acquire(self): return self
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def fetchval(self, sql, account, bot, *extra):
        if bot != 42: return None
        self.choices.add((account, bot))
        return bot
    async def execute(self, sql, account, bot):
        self.choices.discard((account, bot))


class Catalog(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db, self.account = DB(), 123
        app = FastAPI()
        bot_catalog.mount(app, lambda: self.db, lambda: self.account)
        self.client = Client(app)

    async def asyncTearDown(self): await self.client.aclose()

    async def test_subscription_is_local_idempotent_and_account_scoped(self):
        for _ in range(2):
            self.assertEqual((await self.client.post('/api/bots/42/subscribe')).status_code, 200)
        self.account = 456
        await self.client.post('/api/bots/42/unsubscribe')
        self.assertEqual(self.db.choices, {(123, 42)})
        self.account = 123
        await self.client.post('/api/bots/42/unsubscribe')
        self.assertEqual(self.db.choices, set())

    async def test_no_account_or_unknown_bot(self):
        self.assertEqual((await self.client.post('/api/bots/99/subscribe')).status_code, 404)
        self.account = None
        self.assertEqual((await self.client.post('/api/bots/42/subscribe')).status_code, 401)
        self.assertEqual(self.db.choices, set())


if __name__ == '__main__': unittest.main()
