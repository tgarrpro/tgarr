import ast
import asyncio
import time
from pathlib import Path

tree = ast.parse(Path('main.py').read_text(encoding='utf-8'))
functions = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name in ('_note_flood', '_restore_flood_halts')]
scope = {'time': time, '_MTPROTO_HALT_UNTIL': {}}
exec(compile(ast.Module(body=functions, type_ignores=[]), 'main.py', 'exec'), scope)

class Connection:
    def __init__(self): self.rows = {}
    async def execute(self, sql, *args):
        if len(args) == 2:
            key, value = args
            self.rows[key] = str(max(int(self.rows.get(key, 0)), int(value)))
    async def fetch(self, sql):
        return [{'key': k, 'value': v} for k, v in self.rows.items() if k.startswith('mtproto_flood:')]
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass

class Pool:
    def __init__(self): self.conn = Connection()
    def acquire(self): return self.conn

async def run():
    pool = Pool(); scope['db_pool'] = pool
    future = int(time.time()) + 3600
    await scope['_note_flood']('bot_start', future)
    await scope['_note_flood']('bot_start', future - 100)
    pool.conn.rows['mtproto_flood:search_messages'] = str(future + 100)
    pool.conn.rows['mtproto_flood:expired'] = '1'
    pool.conn.rows['mtproto_flood:invalid'] = 'invalid'
    await scope['_restore_flood_halts']()
    assert scope['_MTPROTO_HALT_UNTIL'] == {'bot_start': future, 'search_messages': future + 100}
    print('PASS: per-method FloodWait survives restart; shorter, invalid and expired values cannot override it')

asyncio.run(run())
